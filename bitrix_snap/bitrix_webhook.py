"""Клиент входящего вебхука Битрикс24: проверка прав, загрузка на Диск и создание задач."""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Optional

import requests

from .ai_analyzer import TaskDraft, format_description_for_bitrix
from .config import AppConfig
from .image_utils import PreparedImage

if TYPE_CHECKING:
    from .pipeline import TaskResult

WEBHOOK_RE = re.compile(r"^(https?://[^/]+)/rest/(\d+)/([^/?#]+)(?:/.*)?$", re.IGNORECASE)

PRIORITY_MAP = {
    "low": "0",
    "normal": "1",
    "high": "2",
}


class BitrixError(Exception):
    """Общая ошибка работы с Битрикс24."""


class BitrixAPIError(BitrixError):
    """Ошибка, возвращённая REST API Битрикс24."""

    def __init__(self, code: str, description: str, message: Optional[str] = None) -> None:
        self.code = code
        self.description = description
        super().__init__(message or _translate_bitrix_error(code, description))


@dataclass(frozen=True)
class WebhookInfo:
    """Разобранный URL входящего вебхука Битрикс24."""

    base_url: str
    portal_origin: str
    user_id: int


@dataclass
class ConnectionCheckResult:
    """Результат диагностики входящего вебхука."""

    ok: bool
    user_id: int
    user_name: str
    tasks_ok: bool
    disk_ok: bool
    groups_ok: bool
    messages: list[str]


def _translate_bitrix_error(code: str, description: str) -> str:
    upper = (code or "").upper()
    desc = (description or "").strip()

    if upper == "INVALID_CREDENTIALS":
        return "Неверный адрес или секретный код вебхука Битрикс24 (INVALID_CREDENTIALS)."
    if upper == "INSUFFICIENT_SCOPE":
        return (
            "У вебхука недостаточно прав (insufficient_scope). "
            "Проверьте галочки «Задачи (task)» и «Диск (disk)» в настройках вебхука."
        )
    if upper == "ACCESS_DENIED":
        lower_desc = desc.lower()
        if "commercial" in lower_desc or "subscription" in lower_desc:
            return "REST API / вебхуки недоступны на текущем тарифе или подписке Битрикс24."
        return f"Недостаточно прав в Битрикс24 (ACCESS_DENIED): {desc or 'доступ запрещён'}."
    if upper == "QUOTA_BAD":
        return "На Диске Битрикс24 закончилось свободное место (QUOTA_BAD)."
    if upper in ("QUERY_LIMIT_EXCEEDED", "OPERATION_TIME_LIMIT"):
        return "Превышен лимит запросов к Битрикс24. Повторите попытку через несколько секунд."
    if upper == "ERROR_METHOD_NOT_FOUND":
        return f"Метод не найден или недоступен для выбранных прав вебхука: {desc}."
    if upper == "NO_AUTH_FOUND":
        return "Битрикс24 не получил данные авторизации вебхука."

    if code and desc:
        return f"Ошибка Битрикс24 ({code}): {desc}"
    return f"Ошибка Битрикс24: {code or desc or 'неизвестная ошибка'}"


def parse_webhook_url(raw_url: str) -> WebhookInfo:
    """Разбирает URL входящего вебхука и отбрасывает хвост вроде /profile.json."""
    cleaned = (raw_url or "").strip()
    if not cleaned:
        raise BitrixError("Не указан URL входящего вебхука Битрикс24.")

    match = WEBHOOK_RE.match(cleaned)
    if not match:
        raise BitrixError(
            "Некорректный формат URL вебхука. Ожидается вид:\n"
            "https://портал.bitrix24.ru/rest/ID_пользователя/секретный_код/"
        )

    portal_origin = match.group(1).rstrip("/")
    user_id = int(match.group(2))
    secret = match.group(3).strip()
    if not secret:
        raise BitrixError("В URL вебхука отсутствует секретный код.")

    base_url = f"{portal_origin}/rest/{user_id}/{secret}/"
    return WebhookInfo(base_url=base_url, portal_origin=portal_origin, user_id=user_id)


def _normalize_deadline(raw_deadline: Optional[str]) -> Optional[str]:
    text = (raw_deadline or "").strip()
    if not text:
        return None
    candidate = text.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if dt.hour == 0 and dt.minute == 0 and dt.second == 0 and "T" not in text:
        dt = dt.replace(hour=18, minute=0, second=0)
    return dt.isoformat(timespec="seconds")


def _merge_tags(default_tags: str, draft_tags: list[str]) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()

    for raw in [*(default_tags or "").split(","), *(draft_tags or [])]:
        tag = raw.strip().lstrip("#").strip()
        if not tag:
            continue
        key = tag.lower()
        if key not in seen:
            seen.add(key)
            merged.append(tag)

    return merged


def _extract_task_id(result: Any) -> Optional[str]:
    if isinstance(result, dict):
        task_obj = result.get("task")
        if isinstance(task_obj, dict) and task_obj.get("id") is not None:
            return str(task_obj["id"])
        item_obj = result.get("item")
        if isinstance(item_obj, dict) and item_obj.get("id") is not None:
            return str(item_obj["id"])
        if result.get("id") is not None:
            return str(result["id"])
        if result.get("ID") is not None:
            return str(result["ID"])
    elif isinstance(result, (int, str)) and str(result).strip().isdigit():
        return str(result).strip()
    return None


class BitrixWebhookClient:
    """Обёртка над REST API Битрикс24 через входящий вебхук."""

    def __init__(
        self,
        webhook_url: str,
        session: Optional[requests.Session] = None,
        timeout: int = 30,
    ) -> None:
        self.info = parse_webhook_url(webhook_url)
        self.session = session or requests.Session()
        self.timeout = timeout

    def _call(self, method: str, payload: Optional[dict[str, Any]] = None) -> Any:
        url = f"{self.info.base_url}{method.strip('/')}.json"
        try:
            response = self.session.post(url, json=payload or {}, timeout=self.timeout)
        except requests.RequestException as exc:
            raise BitrixError(f"Ошибка сети при запросе к Битрикс24 ({method}): {exc}") from exc

        try:
            data = response.json()
        except ValueError as exc:
            raise BitrixError(
                f"Битрикс24 вернул неожиданный ответ (HTTP {response.status_code}) для метода {method}."
            ) from exc

        if isinstance(data, dict) and data.get("error"):
            raise BitrixAPIError(
                str(data.get("error", "")),
                str(data.get("error_description", "")),
            )

        if response.status_code >= 400:
            raise BitrixError(f"HTTP {response.status_code} при вызове {method}.")

        if isinstance(data, dict) and "result" in data:
            return data["result"]
        return data

    def test_connection(self) -> ConnectionCheckResult:
        """Проверяет доступность профиля, задач, Диска и проектов."""
        user_id = self.info.user_id
        user_name = f"Пользователь #{user_id}"
        messages: list[str] = []
        tasks_ok = False
        disk_ok = False
        groups_ok = False

        try:
            profile = self._call("profile")
            if isinstance(profile, dict):
                if profile.get("ID") is not None:
                    user_id = int(profile["ID"])
                first = str(profile.get("NAME") or "").strip()
                last = str(profile.get("LAST_NAME") or "").strip()
                full = f"{first} {last}".strip()
                if full:
                    user_name = full
            messages.append(f"Профиль: OK ({user_name}, ID {user_id})")
        except BitrixError as exc:
            messages.append(f"Профиль: {exc}")

        try:
            self._call("tasks.task.list", {"limit": 1})
            tasks_ok = True
            messages.append("Задачи (task): OK")
        except BitrixError as exc:
            messages.append(f"Задачи (task): {exc}")

        try:
            storages = self._call(
                "disk.storage.getList",
                {"filter": {"ENTITY_TYPE": "user", "ENTITY_ID": user_id}},
            )
            if isinstance(storages, list) and storages:
                disk_ok = True
                messages.append("Диск (disk): OK")
            else:
                # Попробуем без строгого фильтра по ENTITY_ID
                all_storages = self._call("disk.storage.getList", {})
                if isinstance(all_storages, list) and any(
                    isinstance(s, dict) and s.get("ENTITY_TYPE") == "user" for s in all_storages
                ):
                    disk_ok = True
                    messages.append("Диск (disk): OK")
                else:
                    messages.append("Диск (disk): личное хранилище не найдено")
        except BitrixError as exc:
            messages.append(f"Диск (disk): {exc}")

        try:
            projects = self.list_user_projects()
            groups_ok = True
            messages.append(f"Проекты (sonet_group): OK (найдено: {len(projects)})")
        except BitrixError as exc:
            messages.append(f"Проекты (sonet_group): {exc}")

        return ConnectionCheckResult(
            ok=tasks_ok,
            user_id=user_id,
            user_name=user_name,
            tasks_ok=tasks_ok,
            disk_ok=disk_ok,
            groups_ok=groups_ok,
            messages=messages,
        )

    def list_user_projects(self) -> list[tuple[int, str]]:
        """Возвращает список рабочих групп и проектов, доступных пользователю."""
        projects: list[tuple[int, str]] = []

        try:
            raw = self._call("sonet_group.user.groups")
            if isinstance(raw, list):
                for item in raw:
                    if not isinstance(item, dict):
                        continue
                    gid = item.get("GROUP_ID") or item.get("ID")
                    gname = item.get("GROUP_NAME") or item.get("NAME")
                    if gid is not None and gname:
                        projects.append((int(gid), str(gname).strip()))
            if projects:
                return sorted(projects, key=lambda pair: pair[1].lower())
        except BitrixError:
            pass

        raw_fallback = self._call(
            "sonet_group.get",
            {"ORDER": {"NAME": "ASC"}},
        )
        if isinstance(raw_fallback, list):
            for item in raw_fallback:
                if not isinstance(item, dict):
                    continue
                gid = item.get("ID") or item.get("GROUP_ID")
                gname = item.get("NAME") or item.get("GROUP_NAME")
                if gid is not None and gname:
                    projects.append((int(gid), str(gname).strip()))

        return sorted(projects, key=lambda pair: pair[1].lower())

    def _find_user_storage_id(self, user_id: int) -> int:
        storages = self._call(
            "disk.storage.getList",
            {"filter": {"ENTITY_TYPE": "user", "ENTITY_ID": user_id}},
        )
        if isinstance(storages, list) and storages:
            first = storages[0]
            if isinstance(first, dict) and first.get("ID") is not None:
                return int(first["ID"])

        all_storages = self._call("disk.storage.getList", {})
        if isinstance(all_storages, list):
            for item in all_storages:
                if (
                    isinstance(item, dict)
                    and item.get("ENTITY_TYPE") == "user"
                    and item.get("ID") is not None
                ):
                    return int(item["ID"])

        raise BitrixError("Не найдено личное хранилище на Диске Битрикс24.")

    def _ensure_folder_id(self, storage_id: int, folder_name: str) -> Optional[int]:
        target_name = (folder_name or "").strip()
        if not target_name:
            return None

        children = self._call(
            "disk.storage.getChildren",
            {"id": storage_id, "filter": {"NAME": target_name, "TYPE": "folder"}},
        )
        if isinstance(children, list):
            for item in children:
                if (
                    isinstance(item, dict)
                    and item.get("TYPE") == "folder"
                    and str(item.get("NAME", "")).strip().lower() == target_name.lower()
                    and item.get("ID") is not None
                ):
                    return int(item["ID"])

        created = self._call(
            "disk.storage.addFolder",
            {"id": storage_id, "data": {"NAME": target_name}},
        )
        if isinstance(created, dict) and created.get("ID") is not None:
            return int(created["ID"])

        return None

    def _complete_two_step_upload(
        self, upload_info: dict[str, Any], image: PreparedImage
    ) -> int:
        upload_url = str(upload_info["uploadUrl"])
        field_name = str(upload_info.get("fieldName") or "file")
        try:
            response = self.session.post(
                upload_url,
                files={field_name: (image.filename, image.data, image.mime_type)},
                timeout=max(self.timeout, 60),
            )
        except requests.RequestException as exc:
            raise BitrixError(f"Ошибка загрузки файла на Диск (uploadUrl): {exc}") from exc

        try:
            data = response.json()
        except ValueError as exc:
            raise BitrixError(
                f"Неожиданный ответ uploadUrl (HTTP {response.status_code})."
            ) from exc

        if isinstance(data, dict) and data.get("error"):
            raise BitrixAPIError(
                str(data.get("error", "")),
                str(data.get("error_description", "")),
            )

        res = data.get("result") if isinstance(data, dict) and "result" in data else data
        if isinstance(res, dict) and res.get("ID") is not None:
            return int(res["ID"])

        raise BitrixError("Не удалось получить ID загруженного файла после шага uploadUrl.")

    def _extract_uploaded_file_id(self, result: Any, image: PreparedImage) -> int:
        if isinstance(result, dict):
            if result.get("ID") is not None:
                return int(result["ID"])
            if result.get("uploadUrl"):
                return self._complete_two_step_upload(result, image)
        raise BitrixError("Битрикс24 не вернул ID объекта Диска при загрузке скриншота.")

    def upload_screenshot(
        self,
        image: PreparedImage,
        user_id: int,
        folder_name: str = "Скриншоты для задач",
    ) -> int:
        """Загружает скриншот на личный Диск пользователя и возвращает ID объекта Диска."""
        storage_id = self._find_user_storage_id(user_id)
        folder_id: Optional[int] = None
        if (folder_name or "").strip():
            try:
                folder_id = self._ensure_folder_id(storage_id, folder_name)
            except BitrixError:
                folder_id = None

        file_b64 = base64.b64encode(image.data).decode("utf-8")
        common_payload = {
            "data": {"NAME": image.filename},
            "fileContent": [image.filename, file_b64],
            "generateUniqueName": True,
        }

        if folder_id is not None:
            try:
                res = self._call(
                    "disk.folder.uploadFile",
                    {"id": folder_id, **common_payload},
                )
                return self._extract_uploaded_file_id(res, image)
            except BitrixError:
                # Резервный вариант — загрузка в корень хранилища
                pass

        res = self._call(
            "disk.storage.uploadFile",
            {"id": storage_id, **common_payload},
        )
        return self._extract_uploaded_file_id(res, image)

    def create_task(
        self,
        draft: TaskDraft,
        image: Optional[PreparedImage],
        config: AppConfig,
        user_comment: str = "",
    ) -> TaskResult:
        """Создаёт задачу в Битрикс24, при возможности прикрепляя скриншот с Диска."""
        from .pipeline import TaskResult

        warnings: list[str] = []
        raw_resp = (config.bitrix_responsible_id or "").strip()
        responsible_id = int(raw_resp) if raw_resp.isdigit() else self.info.user_id

        disk_file_id: Optional[int] = None
        if config.attach_screenshot and image is not None:
            try:
                disk_file_id = self.upload_screenshot(
                    image=image,
                    user_id=self.info.user_id,
                    folder_name=config.disk_folder_name,
                )
            except (BitrixError, requests.RequestException) as exc:
                warnings.append(
                    f"Скриншот не удалось прикрепить (задача создана без вложения): {exc}"
                )

        description = format_description_for_bitrix(draft, user_comment)
        fields: dict[str, Any] = {
            "TITLE": draft.title,
            "DESCRIPTION": description,
            "RESPONSIBLE_ID": responsible_id,
            "CREATED_BY": self.info.user_id,
            "PRIORITY": PRIORITY_MAP.get(draft.priority, "1"),
        }

        if disk_file_id is not None:
            fields["UF_TASK_WEBDAV_FILES"] = [f"n{disk_file_id}"]

        raw_group = (config.bitrix_group_id or "").strip()
        if raw_group.isdigit() and int(raw_group) > 0:
            fields["GROUP_ID"] = int(raw_group)

        if config.auto_deadline and draft.deadline_iso:
            deadline = _normalize_deadline(draft.deadline_iso)
            if deadline:
                fields["DEADLINE"] = deadline

        tags = _merge_tags(config.default_tags, draft.tags)
        if tags:
            fields["TAGS"] = tags

        result = self._call("tasks.task.add", {"fields": fields})
        task_id = _extract_task_id(result)
        task_url = (
            f"{self.info.portal_origin}/company/personal/user/{responsible_id}/tasks/task/view/{task_id}/"
            if task_id
            else None
        )

        return TaskResult(
            title=draft.title,
            description=description,
            mode="webhook",
            task_id=task_id,
            task_url=task_url,
            warnings=warnings,
        )
