"""Анализ скриншотов через Google Gemini Interactions API или OpenAI-совместимые сервисы."""

from __future__ import annotations

import base64
import json
import re
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, Optional

import requests
from google import genai
from google.genai import types
from pydantic import BaseModel, Field, ValidationError

from .config import AppConfig
from .image_utils import PreparedImage

if TYPE_CHECKING:
    from .bitrix_webhook import ExistingTask

FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)
EXPLICIT_TASK_ID_RE = re.compile(r"(?:#(\d{2,9})\b|/tasks/task/view/(\d+)\b)")


class AnalyzerError(Exception):
    """Ошибка анализа скриншота с понятным сообщением для пользователя."""


class TaskDraft(BaseModel):
    """Структурированный черновик задачи, возвращаемый AI-моделью."""

    title: str = Field(
        description="Короткий понятный заголовок задачи на русском языке (до 90 символов)."
    )
    description: str = Field(
        description=(
            "Краткое и структурированное описание задачи на русском языке (обычный текст): "
            "суть проблемы или запроса со скриншота, контекст и ожидаемый результат."
        )
    )
    checklist: list[str] = Field(
        default_factory=list,
        description="Конкретные подзадачи/шаги, если они явно следуют из скриншота или комментария.",
    )
    deadline_iso: Optional[str] = Field(
        default=None,
        description=(
            "Срок выполнения в формате YYYY-MM-DDTHH:MM:SS ТОЛЬКО если дата/срок явно указаны "
            "на скриншоте или в комментарии пользователя. Иначе null."
        ),
    )
    priority: Literal["low", "normal", "high"] = Field(
        default="normal",
        description="Приоритет задачи: high — если указано срочно/критично/блокер; low — несрочно; иначе normal.",
    )
    tags: list[str] = Field(
        default_factory=list,
        description="1–4 коротких тега на русском языке без символа #.",
    )
    relation_type: Literal["new", "subtask", "related"] = Field(
        default="new",
        description=(
            "Связь с существующей задачей из списка: "
            "'subtask' — конкретный шаг/подпункт внутри более крупной задачи; "
            "'related' — самостоятельная, но тесно связанная или зависящая задача; "
            "'new' — отдельная новая задача без явной связи."
        ),
    )
    relation_task_id: Optional[int] = Field(
        default=None,
        description=(
            "Числовой ID существующей задачи из переданного списка (или явно указанный в комментарии), "
            "если relation_type='subtask' или 'related'. Иначе null."
        ),
    )
    relation_reason: Optional[str] = Field(
        default=None,
        description="Короткое пояснение (до 120 символов), почему выбрана связь с этой задачей, или null.",
    )


def format_description_for_bitrix(draft: TaskDraft, user_comment: str = "") -> str:
    """Формирует аккуратный текст описания задачи для Битрикс24."""
    parts: list[str] = []

    desc = (draft.description or "").strip()
    if desc:
        parts.append(desc)

    steps = [item.strip() for item in draft.checklist if item and item.strip()]
    if steps:
        lines = ["Шаги:"] + [f"• {step}" for step in steps]
        parts.append("\n".join(lines))

    comment = (user_comment or "").strip()
    if comment:
        parts.append(f"Комментарий пользователя: {comment}")

    return "\n\n".join(parts).strip() or "Задача создана автоматически по скриншоту."


def build_http_options(
    proxy: str = "",
    base_url: str = "",
    timeout_ms: int = 90_000,
) -> types.HttpOptions:
    """Собирает HttpOptions для клиента google-genai с поддержкой прокси и base_url."""
    kwargs: dict[str, object] = {"timeout": timeout_ms}

    clean_proxy = (proxy or "").strip()
    if clean_proxy:
        kwargs["client_args"] = {"proxy": clean_proxy}

    clean_base_url = (base_url or "").strip().rstrip("/")
    if clean_base_url:
        kwargs["base_url"] = clean_base_url

    return types.HttpOptions(**kwargs)


def _strip_code_fences(text: str) -> str:
    match = FENCE_RE.match(text)
    if match:
        return match.group(1).strip()
    return text.strip()


def _extract_json_object(raw_text: str) -> str:
    cleaned = _strip_code_fences(raw_text)
    if not cleaned:
        return ""
    if cleaned.startswith("{") and cleaned.endswith("}"):
        return cleaned
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return cleaned[start : end + 1].strip()
    return cleaned


def _extract_explicit_task_ids(user_comment: str) -> set[int]:
    ids: set[int] = set()
    for match in EXPLICIT_TASK_ID_RE.finditer(user_comment or ""):
        raw = match.group(1) or match.group(2)
        if raw and raw.isdigit():
            val = int(raw)
            if val > 0:
                ids.add(val)
    return ids


def _format_existing_tasks_block(existing_tasks: list[ExistingTask]) -> str:
    if not existing_tasks:
        return ""
    lines = ["Открытые задачи пользователя в Битрикс24 (можно ссылаться только на эти ID):"]
    for task in existing_tasks:
        line = f"- #{task.task_id}: {task.title}"
        if task.parent_id:
            line += f" [подзадача #{task.parent_id}]"
        if task.description_snippet:
            line += f" — {task.description_snippet}"
        lines.append(line)
    return "\n".join(lines)


def _coerce_raw_relation_fields(parsed: dict[str, Any]) -> dict[str, Any]:
    out = dict(parsed)
    rel_type = str(out.get("relation_type") or "new").strip().lower()
    if rel_type not in ("new", "subtask", "related"):
        rel_type = "new"
    out["relation_type"] = rel_type

    raw_id = out.get("relation_task_id")
    if raw_id is None or raw_id == "" or str(raw_id).strip().lower() in ("null", "none"):
        out["relation_task_id"] = None
    elif isinstance(raw_id, bool):
        out["relation_task_id"] = None
    elif isinstance(raw_id, int):
        out["relation_task_id"] = raw_id if raw_id > 0 else None
    else:
        digits = str(raw_id).strip().lstrip("#").strip()
        out["relation_task_id"] = int(digits) if digits.isdigit() and int(digits) > 0 else None

    return out


def _normalize_draft(
    draft: TaskDraft,
    allowed_task_ids: Optional[set[int]] = None,
) -> TaskDraft:
    title = (draft.title or "").strip() or "Задача по скриншоту"
    if len(title) > 250:
        title = title[:247].rstrip() + "..."

    deadline = (draft.deadline_iso or "").strip() or None
    if deadline and deadline.lower() in ("null", "none"):
        deadline = None

    rel_type: Literal["new", "subtask", "related"] = draft.relation_type
    rel_id = draft.relation_task_id
    rel_reason = (draft.relation_reason or "").strip() or None

    if rel_type == "new" or rel_id is None or rel_id <= 0:
        rel_type = "new"
        rel_id = None
        rel_reason = None
    elif allowed_task_ids is not None and rel_id not in allowed_task_ids:
        # Защита от выдуманного моделью несуществующего ID задачи
        rel_type = "new"
        rel_id = None
        rel_reason = None
    elif rel_reason and len(rel_reason) > 160:
        rel_reason = rel_reason[:157].rstrip() + "..."

    return draft.model_copy(
        update={
            "title": title,
            "description": (draft.description or "").strip(),
            "deadline_iso": deadline,
            "tags": [t.strip().lstrip("#") for t in draft.tags if t and t.strip()],
            "relation_type": rel_type,
            "relation_task_id": rel_id,
            "relation_reason": rel_reason,
        }
    )


def _build_system_instruction(
    config: AppConfig,
    current_dt: datetime,
    has_existing_tasks: bool = False,
) -> str:
    dt_str = current_dt.strftime("%Y-%m-%d %H:%M")
    weekday_names = [
        "понедельник",
        "вторник",
        "среда",
        "четверг",
        "пятница",
        "суббота",
        "воскресенье",
    ]
    weekday = weekday_names[current_dt.weekday()]

    lines = [
        "Ты — ассистент, который превращает скриншот (и необязательный комментарий пользователя) "
        "в готовую задачу для Битрикс24.",
        "Пиши на русском языке, чётко и по делу, без канцелярита и лишних вступлений.",
        "Правила:",
        "- Не выдумывай факты, имена, ссылки, суммы или сроки, которых нет на скриншоте или в комментарии.",
        "- Заголовок (title): формулируй как действие (например: «Исправить ошибку оплаты на шаге 2» "
        "или «Ответить клиенту по счёту №145»), кратко и понятно.",
        "- Описание (description): обычный текст без Markdown-таблиц. Укажи, что видно на скриншоте "
        "и что нужно сделать.",
        "- Если на скриншоте есть текст ошибки, номер заказа/счёта, URL или важные детали — сохрани их точно.",
        "- Чек-лист (checklist): заполняй только если реально есть 2+ понятных шага.",
        f"- Текущая дата и время: {dt_str} ({weekday}). Поле deadline_iso заполняй в формате "
        "YYYY-MM-DDTHH:MM:SS ТОЛЬКО если срок явно виден на скриншоте или написан в комментарии "
        "(относительные даты вроде «завтра» или «в пятницу» пересчитывай от текущей даты; если время не "
        "указано — ставь 18:00:00). Если срока нет — верни null.",
        "- Приоритет (priority): high только если явно есть срочность/блокер/ошибка продакшена; иначе normal.",
    ]

    if has_existing_tasks:
        lines.extend(
            [
                "- Связь с существующими задачами (relation_type, relation_task_id, relation_reason):",
                "  • Выбирай 'subtask', если скриншот — это конкретный подпункт, доработка или шаг внутри "
                "существующей более крупной задачи (если подходящая задача сама является подзадачей, "
                "предпочитай корневую родительскую задачу).",
                "  • Выбирай 'related', если это самостоятельная задача, но явно зависящая от существующей "
                "или относящаяся к той же заявке/клиенту/сбою.",
                "  • Выбирай 'new' (и relation_task_id=null, relation_reason=null), если уверенной связи нет — "
                "лучше создать новую задачу, чем привязать ошибочно.",
                "  • Если пользователь явно указал номер #ID или ссылку на задачу в комментарии, учитывай этот ID.",
                "  • Никогда не выдумывай ID: можно использовать только ID из списка открытых задач или комментария.",
            ]
        )
    else:
        lines.append("- Связь: ставь relation_type='new', relation_task_id=null, relation_reason=null.")

    lines.append("- Верни ответ строго в заданной JSON-схеме.")

    extra = (config.custom_prompt_instructions or "").strip()
    if extra:
        lines.append(f"\nДополнительные правила пользователя:\n{extra}")

    return "\n".join(lines)


def _build_openai_system_instruction(
    config: AppConfig,
    current_dt: datetime,
    has_existing_tasks: bool = False,
) -> str:
    base = _build_system_instruction(config, current_dt, has_existing_tasks=has_existing_tasks)
    rel_schema = ""
    if has_existing_tasks:
        rel_schema = (
            ',\n  "relation_type": "new | subtask | related",\n'
            '  "relation_task_id": "числовой ID или null",\n'
            '  "relation_reason": "короткая причина или null"'
        )
    schema_hint = (
        "\n\nВерни ТОЛЬКО валидный JSON-объект (без markdown-блоков и пояснений) "
        "со следующими ключами:\n"
        "{\n"
        '  "title": "короткий заголовок задачи (string)",\n'
        '  "description": "описание задачи (string)",\n'
        '  "checklist": ["шаг 1", "шаг 2"],\n'
        '  "deadline_iso": "YYYY-MM-DDTHH:MM:SS или null",\n'
        '  "priority": "low | normal | high",\n'
        '  "tags": ["тег1", "тег2"]'
        f"{rel_schema}\n"
        "}"
    )
    return base + schema_hint


def _translate_gemini_error(exc: Exception) -> str:
    msg = str(exc)
    lower = msg.lower()

    if "user location is not supported" in lower or "location is not supported" in lower:
        return (
            "Google Gemini API недоступен из вашего текущего региона/IP. "
            "Укажите прокси или переключитесь на OpenAI-совместимый сервис (ProxyAPI / VseGPT) "
            "на вкладке «AI»."
        )
    if "api_key_invalid" in lower or "invalid api key" in lower or "401" in lower or "unauthenticated" in lower:
        return (
            "Неверный API-ключ Google Gemini. Проверьте ключ на вкладке «AI» "
            "или выпустите новый в Google AI Studio."
        )
    if "403" in lower or "permission_denied" in lower or "permission denied" in lower:
        return (
            "Доступ к Gemini API запрещён (403). Проверьте права API-ключа, квоты "
            "или необходимость прокси на вкладке «AI»."
        )
    if "429" in lower or "resource_exhausted" in lower or "quota" in lower or "rate limit" in lower:
        return (
            "Превышен лимит запросов к Google Gemini (429). "
            "Подождите минуту или выберите более лёгкую модель Gemini 3.5 Flash-Lite."
        )
    if any(
        token in lower
        for token in (
            "proxy",
            "socks",
            "connecterror",
            "connection refused",
            "timed out",
            "timeout",
            "name resolution",
            "getaddrinfo",
            "ssl",
            "network",
        )
    ):
        return (
            f"Ошибка сети при обращении к Gemini API: {msg}. "
            "Проверьте интернет-соединение и настройки прокси на вкладке «AI»."
        )

    return f"Не удалось разобрать скриншот через Gemini: {msg}"


def _build_openai_headers(base_url: str, api_key: str) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if "vibecode.bitrix24" in base_url.lower():
        headers["X-Api-Key"] = api_key
    return headers


def _build_requests_proxies(proxy: str) -> Optional[dict[str, str]]:
    clean_proxy = (proxy or "").strip()
    if not clean_proxy:
        return None
    return {"http": clean_proxy, "https": clean_proxy}


def _openai_chat_endpoint(base_url: str) -> str:
    clean = (base_url or "").strip().rstrip("/")
    if clean.endswith("/chat/completions"):
        return clean
    return f"{clean}/chat/completions"


def _openai_models_endpoint(base_url: str) -> str:
    clean = (base_url or "").strip().rstrip("/")
    if clean.endswith("/chat/completions"):
        clean = clean[: -len("/chat/completions")].rstrip("/")
    if clean.endswith("/models"):
        return clean
    return f"{clean}/models"


def _extract_error_detail(response: requests.Response) -> str:
    try:
        payload = response.json()
        if isinstance(payload, dict):
            err = payload.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or err.get("code") or payload)
            if err:
                return str(err)
            if payload.get("message"):
                return str(payload["message"])
    except ValueError:
        pass
    text = (getattr(response, "text", "") or "").strip()
    return text[:300]


def _translate_openai_http_error(status_code: int, detail: str) -> str:
    if status_code == 401:
        return (
            "Неверный API-ключ OpenAI-совместимого сервиса (401). "
            "Проверьте ключ на вкладке «AI»."
        )
    if status_code == 402:
        return f"Недостаточно средств на балансе AI-сервиса (402): {detail or 'пополните баланс'}."
    if status_code == 403:
        return f"Доступ к AI-сервису запрещён (403): {detail or 'проверьте права ключа или регион'}."
    if status_code == 404:
        return (
            "Неверный Base URL или имя модели (404). "
            f"Проверьте адрес и модель на вкладке «AI». ({detail})"
        )
    if status_code == 429:
        return f"Превышен лимит запросов к AI-сервису (429): {detail or 'повторите позже'}."
    return f"Ошибка AI-сервиса (HTTP {status_code}): {detail or 'неизвестная ошибка'}."


def _extract_openai_content(data: dict[str, Any]) -> str:
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("text"):
                parts.append(str(item["text"]))
        return "\n".join(parts)
    return ""


def list_openai_models(
    base_url: str,
    api_key: str,
    proxy: str = "",
    session: Optional[requests.Session] = None,
) -> list[str]:
    """Загружает список доступных моделей через GET /models OpenAI-совместимого API."""
    clean_url = (base_url or "").strip()
    clean_key = (api_key or "").strip()
    if not clean_url:
        raise AnalyzerError("Сначала укажите Base URL OpenAI-совместимого сервиса.")
    if not clean_key:
        raise AnalyzerError("Сначала укажите API-ключ.")

    endpoint = _openai_models_endpoint(clean_url)
    headers = _build_openai_headers(clean_url, clean_key)
    proxies = _build_requests_proxies(proxy)
    http = session or requests.Session()

    try:
        response = http.get(endpoint, headers=headers, proxies=proxies, timeout=30)
    except requests.RequestException as exc:
        raise AnalyzerError(f"Ошибка сети при запросе списка моделей: {exc}") from exc

    if response.status_code >= 400:
        detail = _extract_error_detail(response)
        raise AnalyzerError(_translate_openai_http_error(response.status_code, detail))

    try:
        payload = response.json()
    except ValueError as exc:
        raise AnalyzerError("Сервер вернул некорректный JSON со списком моделей.") from exc

    items = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise AnalyzerError("Неожиданный формат ответа /models.")

    model_ids: list[str] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, dict) and item.get("id"):
            mid = str(item["id"]).strip()
        elif isinstance(item, str):
            mid = item.strip()
        else:
            continue
        if mid and mid not in seen:
            seen.add(mid)
            model_ids.append(mid)

    return sorted(model_ids, key=str.lower)


def _analyze_with_gemini(
    image: PreparedImage,
    config: AppConfig,
    user_comment: str,
    current_dt: datetime,
    existing_tasks: Optional[list[ExistingTask]] = None,
) -> TaskDraft:
    api_key = (config.gemini_api_key or "").strip()
    if not api_key:
        raise AnalyzerError(
            "Не указан API-ключ Google Gemini. Откройте настройки → вкладка «AI»."
        )

    tasks_list = list(existing_tasks or [])
    explicit_ids = _extract_explicit_task_ids(user_comment)
    allowed_ids = {t.task_id for t in tasks_list} | explicit_ids
    has_context = bool(tasks_list or explicit_ids)

    system_instruction = _build_system_instruction(config, current_dt, has_existing_tasks=has_context)
    model = (config.gemini_model or "gemini-4-hydrogen").strip() or "gemini-4-hydrogen"

    user_prompt = "Разбери приложенный скриншот и сформируй задачу для Битрикс24."
    comment = (user_comment or "").strip()
    if comment:
        user_prompt += f"\n\nКомментарий пользователя к скриншоту: {comment}"
    tasks_block = _format_existing_tasks_block(tasks_list)
    if tasks_block:
        user_prompt += f"\n\n{tasks_block}"

    image_b64 = base64.b64encode(image.data).decode("utf-8")
    http_options = build_http_options(
        proxy=config.gemini_proxy,
        base_url=config.gemini_base_url,
        timeout_ms=90_000,
    )

    try:
        with genai.Client(api_key=api_key, http_options=http_options) as client:
            interaction = client.interactions.create(
                model=model,
                system_instruction=system_instruction,
                input=[
                    {"type": "text", "text": user_prompt},
                    {
                        "type": "image",
                        "data": image_b64,
                        "mime_type": image.mime_type,
                    },
                ],
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": TaskDraft.model_json_schema(),
                },
                store=False,
            )
    except AnalyzerError:
        raise
    except Exception as exc:
        raise AnalyzerError(_translate_gemini_error(exc)) from exc

    raw_output = getattr(interaction, "output_text", None) or ""
    cleaned = _extract_json_object(raw_output)
    if not cleaned:
        raise AnalyzerError("Gemini вернул пустой ответ. Попробуйте отправить скриншот ещё раз.")

    try:
        draft = TaskDraft.model_validate_json(cleaned)
    except ValidationError as exc:
        raise AnalyzerError(
            f"Gemini вернул ответ в неожиданном формате JSON: {exc}"
        ) from exc

    return _normalize_draft(draft, allowed_task_ids=allowed_ids)


def _analyze_with_openai_compat(
    image: PreparedImage,
    config: AppConfig,
    user_comment: str,
    current_dt: datetime,
    session: Optional[requests.Session] = None,
    existing_tasks: Optional[list[ExistingTask]] = None,
) -> TaskDraft:
    base_url = (config.openai_base_url or "").strip()
    api_key = (config.openai_api_key or "").strip()
    model = (config.openai_model or "").strip()

    if not base_url:
        raise AnalyzerError("Не указан Base URL OpenAI-совместимого API (вкладка «AI»).")
    if not api_key:
        raise AnalyzerError("Не указан API-ключ OpenAI-совместимого сервиса (вкладка «AI»).")
    if not model:
        raise AnalyzerError("Не указана модель OpenAI-совместимого сервиса (вкладка «AI»).")

    tasks_list = list(existing_tasks or [])
    explicit_ids = _extract_explicit_task_ids(user_comment)
    allowed_ids = {t.task_id for t in tasks_list} | explicit_ids
    has_context = bool(tasks_list or explicit_ids)

    endpoint = _openai_chat_endpoint(base_url)
    headers = _build_openai_headers(base_url, api_key)
    proxies = _build_requests_proxies(config.openai_proxy)
    system_instruction = _build_openai_system_instruction(
        config,
        current_dt,
        has_existing_tasks=has_context,
    )

    user_prompt = "Разбери приложенный скриншот и сформируй задачу для Битрикс24 в формате JSON."
    comment = (user_comment or "").strip()
    if comment:
        user_prompt += f"\n\nКомментарий пользователя к скриншоту: {comment}"
    tasks_block = _format_existing_tasks_block(tasks_list)
    if tasks_block:
        user_prompt += f"\n\n{tasks_block}"

    image_b64 = base64.b64encode(image.data).decode("utf-8")
    body: dict[str, Any] = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": system_instruction},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{image.mime_type};base64,{image_b64}"},
                    },
                ],
            },
        ],
        "response_format": {"type": "json_object"},
    }

    http = session or requests.Session()
    try:
        response = http.post(endpoint, headers=headers, json=body, proxies=proxies, timeout=90)
        if response.status_code == 400:
            detail_lower = _extract_error_detail(response).lower()
            if "response_format" in detail_lower or "json_object" in detail_lower:
                body_no_format = dict(body)
                body_no_format.pop("response_format", None)
                response = http.post(
                    endpoint,
                    headers=headers,
                    json=body_no_format,
                    proxies=proxies,
                    timeout=90,
                )
    except requests.RequestException as exc:
        raise AnalyzerError(
            f"Ошибка сети при обращении к AI-сервису: {exc}. "
            "Проверьте интернет, Base URL и настройки прокси на вкладке «AI»."
        ) from exc

    if response.status_code >= 400:
        detail = _extract_error_detail(response)
        raise AnalyzerError(_translate_openai_http_error(response.status_code, detail))

    try:
        data = response.json()
    except ValueError as exc:
        raise AnalyzerError("AI-сервис вернул некорректный JSON-ответ.") from exc

    raw_content = _extract_openai_content(data if isinstance(data, dict) else {})
    cleaned = _extract_json_object(raw_content)
    if not cleaned:
        raise AnalyzerError("AI-сервис вернул пустой ответ. Попробуйте ещё раз.")

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            parsed = _coerce_raw_relation_fields(parsed)
        draft = TaskDraft.model_validate(parsed)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise AnalyzerError(
            f"AI-сервис вернул ответ в неожиданном формате JSON: {exc}"
        ) from exc

    return _normalize_draft(draft, allowed_task_ids=allowed_ids)


def analyze_screenshot(
    image: PreparedImage,
    config: AppConfig,
    user_comment: str = "",
    now: Optional[datetime] = None,
    existing_tasks: Optional[list[ExistingTask]] = None,
) -> TaskDraft:
    """Анализирует скриншот выбранным AI-провайдером и возвращает TaskDraft (со связью при наличии)."""
    current_dt = now or datetime.now()
    if config.ai_provider == "openai_compat":
        return _analyze_with_openai_compat(
            image,
            config,
            user_comment,
            current_dt,
            existing_tasks=existing_tasks,
        )
    return _analyze_with_gemini(
        image,
        config,
        user_comment,
        current_dt,
        existing_tasks=existing_tasks,
    )
