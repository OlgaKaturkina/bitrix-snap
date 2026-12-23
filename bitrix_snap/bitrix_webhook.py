"""Клиент входящего вебхука Битрикс24: keep-alive сессии, кэш Диска и создание задач."""

from __future__ import annotations

import base64
import re
import threading
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Optional

import requests
from requests.adapters import HTTPAdapter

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

_CACHE_LOCK = threading.Lock()
_SESSION_POOL: dict[str, requests.Session] = {}
_STORAGE_CACHE: dict[tuple[str, int], int] = {}
_FOLDER_CACHE: dict[tuple[str, int, str], int] = {}


def _get_shared_session(portal_origin: str) -> requests.Session:
    with _CACHE_LOCK:
        session = _SESSION_POOL.get(portal_origin)
        if session is None:
            session = requests.Session()
            adapter = HTTPAdapter(pool_connections=4, pool_maxsize=8)
            session.mount("https://", adapter)
            session.mount("http://", adapter)
            _SESSION_POOL[portal_origin] = session
        return session


def clear_disk_cache() -> None:
    """Очищает кэш ID хранилищ и папок Диска Битрикс24."""
    with _CACHE_LOCK:
        _STORAGE_CACHE.clear()
        _FOLDER_CACHE.clear()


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
        use_cache: Optional[bool] = None,
    ) -> None:
        self.info = parse_webhook_url(webhook_url)
        self.session = session if session is not None else _get_shared_session(self.info.portal_origin)
        self.timeout = timeout
        self._use_cache = (session is None) if use_cache is None else bool(use_cache)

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

    def _resolve_storage_id(self, user_id: int, force_refresh: bool = False) -> tuple[int, bool]:
        key = (self.info.base_url, user_id)
        if self._use_cache and not force_refresh:
            with _CACHE_LOCK:
                cached = _STORAGE_CACHE.get(key)
            if cached is not None:
                return cached, True

        storage_id = self._find_user_storage_id(user_id)
        if self._use_cache:
            with _CACHE_LOCK:
                _STORAGE_CACHE[key] = storage_id
        return storage_id, False

    def _resolve_folder_id(
        self,
        storage_id: int,
        folder_name: str,
        force_refresh: bool = False,
    ) -> tuple[Optional[int], bool]:
        norm_name = (folder_name or "").strip().lower()
        if not norm_name:
            return None, False

        key = (self.info.base_url, storage_id, norm_name)
        if self._use_cache and not force_refresh:
            with _CACHE_LOCK:
                cached = _FOLDER_CACHE.get(key)
            if cached is not None:
                return cached, True

        folder_id = self._ensure_folder_id(storage_id, folder_name)
        if self._use_cache and folder_id is not None:
            with _CACHE_LOCK:
                _FOLDER_CACHE[key] = folder_id
        return folder_id, False

    def _invalidate_disk_entries(self, user_id: int, storage_id: Optional[int], folder_name: str) -> None:
        if not self._use_cache:
            return
        norm_name = (folder_name or "").strip().lower()
        with _CACHE_LOCK:
            _STORAGE_CACHE.pop((self.info.base_url, user_id), None)
            if storage_id is not None and norm_name:
                _FOLDER_CACHE.pop((self.info.base_url, storage_id, norm_name), None)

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
        """Загружает скриншот на личный Диск пользователя (с кэшем storage_id и folder_id)."""
        storage_id, used_cached_storage = self._resolve_storage_id(user_id)
        folder_id: Optional[int] = None
        used_cached_folder = False
        if (folder_name or "").strip():
            try:
                folder_id, used_cached_folder = self._resolve_folder_id(storage_id, folder_name)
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
                if used_cached_folder or used_cached_storage:
                    self._invalidate_disk_entries(user_id, storage_id, folder_name)
                    try:
                        storage_id, used_cached_storage = self._resolve_storage_id(
                            user_id, force_refresh=True
                        )
                        folder_id, used_cached_folder = self._resolve_folder_id(
                            storage_id, folder_name, force_refresh=True
                        )
                        if folder_id is not None:
                            res = self._call(
                                "disk.folder.uploadFile",
                                {"id": folder_id, **common_payload},
                            )
                            return self._extract_uploaded_file_id(res, image)
                    except BitrixError:
                        # Переходим к резервной загрузке в корень хранилища
                        pass

        try:
            res = self._call(
                "disk.storage.uploadFile",
                {"id": storage_id, **common_payload},
            )
            return self._extract_uploaded_file_id(res, image)
        except BitrixError:
            if used_cached_storage:
                self._invalidate_disk_entries(user_id, storage_id, folder_name)
                storage_id, _ = self._resolve_storage_id(user_id, force_refresh=True)
                res = self._call(
                    "disk.storage.uploadFile",
                    {"id": storage_id, **common_payload},
                )
                return self._extract_uploaded_file_id(res, image)
            raise

    def create_task(
        self,
        draft: TaskDraft,
        image: Optional[PreparedImage],
        config: AppConfig,
        user_comment: str = "",
        preuploaded_disk_file_id: Optional[int] = None,
        skip_upload: bool = False,
        extra_warnings: Optional[list[str]] = None,
    ) -> TaskResult:
        """Создаёт задачу в Битрикс24, используя предзагруженный или новый файл с Диска."""
        from .pipeline import TaskResult

        warnings: list[str] = list(extra_warnings or [])
        raw_resp = (config.bitrix_responsible_id or "").strip()
        responsible_id = int(raw_resp) if raw_resp.isdigit() else self.info.user_id

        disk_file_id: Optional[int] = preuploaded_disk_file_id if skip_upload else None
        if not skip_upload and config.attach_screenshot and image is not None:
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
