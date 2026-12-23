"""Юнит-тесты «Задачника» (branding, assets, config, theme, win_integration, image_utils, ai_analyzer, bitrix_webhook, email_sender, updater, pipeline)."""

from __future__ import annotations

import base64
import io
import json
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from bitrix_snap import (
    APP_ID,
    APP_NAME,
    __version__,
    ai_analyzer,
    bitrix_webhook,
    config,
    email_sender,
    image_utils,
    pipeline,
    theme,
    updater,
    win_integration,
)


def _make_png_bytes(width: int = 120, height: int = 80, color=(20, 120, 220)) -> bytes:
    img = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_rgba_bytes(width: int = 100, height: int = 100) -> bytes:
    img = Image.new("RGBA", (width, height), (255, 0, 0, 128))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


class _FakeResponse:
    def __init__(
        self,
        payload: dict | list | None = None,
        status_code: int = 200,
        content: bytes = b"",
        text: str = "",
    ) -> None:
        self._payload = payload
        self.status_code = status_code
        self.content = content
        self.text = text or (json.dumps(payload, ensure_ascii=False) if payload is not None else "")

    def json(self):
        if self._payload is None:
            raise ValueError("No JSON")
        return self._payload


# --- config.py ---

def test_config_roundtrip_and_env_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_path = tmp_path / "nested" / "config.json"
    monkeypatch.setenv("BITRIXSNAP_CONFIG_PATH", str(cfg_path))
    assert config.get_config_path() == cfg_path

    default_cfg = config.load_config()
    assert default_cfg.delivery_mode == "webhook"
    assert default_cfg.ai_provider == "gemini"
    assert default_cfg.gemini_model == "gemini-4-hydrogen"
    assert default_cfg.update_repo == "OlgaKaturkina/bitrix-snap"
    assert default_cfg.bitrix_task_email == ""

    updated = default_cfg.model_copy(
        update={
            "bitrix_webhook_url": "https://b24.example.ru/rest/7/secret123/",
            "ai_provider": "openai_compat",
            "openai_api_key": "sk-test",
            "github_token": "github_pat_test",
            "default_tags": "баг, входящие",
        }
    )
    saved = config.save_config(updated)
    assert saved == cfg_path
    loaded = config.load_config()
    assert loaded.bitrix_webhook_url == "https://b24.example.ru/rest/7/secret123/"
    assert loaded.ai_provider == "openai_compat"
    assert loaded.openai_api_key == "sk-test"
    assert loaded.github_token == "github_pat_test"
    assert loaded.default_tags == "баг, входящие"


def test_config_malformed_json_returns_default(tmp_path: Path) -> None:
    bad = tmp_path / "config.json"
    bad.write_text("{broken json", encoding="utf-8")
    loaded = config.load_config(bad)
    assert loaded == config.AppConfig()


def test_validate_ready_for_send() -> None:
    empty_wh = config.AppConfig(delivery_mode="webhook")
    assert len(config.validate_ready_for_send(empty_wh)) == 2

    ready_wh = config.AppConfig(
        delivery_mode="webhook",
        gemini_api_key="key",
        bitrix_webhook_url="https://example.ru/rest/1/abc/",
    )
    assert config.validate_ready_for_send(ready_wh) == []

    empty_openai = config.AppConfig(
        delivery_mode="webhook",
        ai_provider="openai_compat",
        openai_base_url="",
        openai_api_key="",
        openai_model="",
        bitrix_webhook_url="https://example.ru/rest/1/abc/",
    )
    errs_openai = config.validate_ready_for_send(empty_openai)
    assert len(errs_openai) == 3

    ready_openai = config.AppConfig(
        delivery_mode="webhook",
        ai_provider="openai_compat",
        openai_base_url="https://api.proxyapi.ru/openai/v1",
        openai_api_key="sk-123",
        openai_model="gpt-4o-mini",
        bitrix_webhook_url="https://example.ru/rest/1/abc/",
    )
    assert config.validate_ready_for_send(ready_openai) == []

    empty_email = config.AppConfig(delivery_mode="email", gemini_api_key="key")
    assert len(config.validate_ready_for_send(empty_email)) == 3


# --- image_utils.py ---

def test_sanitize_filename() -> None:
    assert image_utils.sanitize_filename('bad:name*with/slashes?.PNG') == "bad_name_with_slashes_.png"
    default_name = image_utils.sanitize_filename("")
    assert default_name.startswith("screenshot_") and default_name.endswith(".png")
    long_name = "a" * 200 + ".png"
    sanitized = image_utils.sanitize_filename(long_name)
    assert len(sanitized) <= 120 and sanitized.endswith(".png")


def test_prepare_image_resizes_and_keeps_png() -> None:
    raw = _make_png_bytes(width=3000, height=1500)
    prepared = image_utils.prepare_image_bytes(raw, source_name="screen:1.png", max_side=2048)
    assert prepared.mime_type == "image/png"
    assert prepared.width == 2048
    assert prepared.height == 1024
    assert prepared.filename == "screen_1.png"


def test_prepare_image_falls_back_to_jpeg_when_oversized() -> None:
    raw = _make_rgba_bytes(width=200, height=200)
    prepared = image_utils.prepare_image_bytes(raw, source_name="alpha.png", max_bytes=100)
    assert prepared.mime_type == "image/jpeg"
    assert prepared.filename == "alpha.jpg"
    assert prepared.data.startswith(b"\xff\xd8")


# --- ai_analyzer.py (Gemini & OpenAI-compatible) ---

def test_format_description_for_bitrix() -> None:
    draft = ai_analyzer.TaskDraft(
        title="Поправить кнопку",
        description="На странице оплаты кнопка уехала вправо.",
        checklist=["Проверить CSS", "Протестировать на мобильном"],
    )
    text = ai_analyzer.format_description_for_bitrix(draft, "срочно до вечера")
    assert "На странице оплаты кнопка уехала вправо." in text
    assert "Шаги:\n• Проверить CSS\n• Протестировать на мобильном" in text
    assert "Комментарий пользователя: срочно до вечера" in text


def test_build_http_options_with_proxy_and_base_url() -> None:
    opts = ai_analyzer.build_http_options(
        proxy="socks5://user:pass@127.0.0.1:1080",
        base_url="https://proxy.example.com/",
        timeout_ms=60_000,
    )
    assert opts.timeout == 60_000
    assert opts.base_url == "https://proxy.example.com"
    assert opts.client_args == {"proxy": "socks5://user:pass@127.0.0.1:1080"}


def test_analyze_screenshot_uses_interactions_api() -> None:
    img = image_utils.prepare_image_bytes(_make_png_bytes(), source_name="bug.png")
    cfg = config.AppConfig(
        ai_provider="gemini",
        gemini_api_key="test-key",
        gemini_model="gemini-4-hydrogen",
        gemini_proxy="http://127.0.0.1:8080",
    )

    payload = {
        "title": "Исправить ошибку 500",
        "description": "При сохранении заказа возвращается 500.",
        "checklist": ["Проверить логи", "Воспроизвести локально"],
        "deadline_iso": "2026-12-25T18:00:00",
        "priority": "high",
        "tags": ["#ошибка", "бэкенд"],
    }
    fake_interaction = SimpleNamespace(output_text=f"```json\n{json.dumps(payload, ensure_ascii=False)}\n```")
    fake_client = MagicMock()
    fake_client.__enter__.return_value = fake_client
    fake_client.__exit__.return_value = False
    fake_client.interactions.create.return_value = fake_interaction

    with patch.object(ai_analyzer.genai, "Client", return_value=fake_client) as mock_client_cls:
        draft = ai_analyzer.analyze_screenshot(
            image=img,
            config=cfg,
            user_comment="срочно",
            now=datetime(2026, 12, 23, 10, 0),
        )

    assert mock_client_cls.call_count == 1
    _, client_kwargs = mock_client_cls.call_args
    assert client_kwargs["api_key"] == "test-key"
    assert client_kwargs["http_options"].client_args == {"proxy": "http://127.0.0.1:8080"}

    _, call_kwargs = fake_client.interactions.create.call_args
    assert call_kwargs["model"] == "gemini-4-hydrogen"
    assert call_kwargs["store"] is False
    assert "response_mime_type" not in call_kwargs
    assert call_kwargs["response_format"]["type"] == "text"
    assert call_kwargs["response_format"]["mime_type"] == "application/json"
    assert call_kwargs["input"][1]["type"] == "image"
    assert base64.b64decode(call_kwargs["input"][1]["data"]) == img.data

    assert draft.title == "Исправить ошибку 500"
    assert draft.priority == "high"
    assert draft.tags == ["ошибка", "бэкенд"]


def test_analyze_screenshot_maps_geo_error() -> None:
    img = image_utils.prepare_image_bytes(_make_png_bytes())
    cfg = config.AppConfig(ai_provider="gemini", gemini_api_key="test-key")
    fake_client = MagicMock()
    fake_client.__enter__.return_value = fake_client
    fake_client.__exit__.return_value = False
    fake_client.interactions.create.side_effect = RuntimeError("User location is not supported for the API use.")

    with patch.object(ai_analyzer.genai, "Client", return_value=fake_client):
        with pytest.raises(ai_analyzer.AnalyzerError, match="прокси"):
            ai_analyzer.analyze_screenshot(img, cfg)


def test_openai_compat_analyzer_retries_without_response_format_and_sets_vibecode_header() -> None:
    img = image_utils.prepare_image_bytes(_make_png_bytes(), source_name="vibe.png")
    cfg = config.AppConfig(
        ai_provider="openai_compat",
        openai_base_url="https://vibecode.bitrix24.tech/v1",
        openai_api_key="vibe_secret",
        openai_model="bitrix/bitrixgpt-5.5",
        openai_proxy="http://127.0.0.1:8888",
    )

    calls: list[dict] = []

    def fake_post(url, headers=None, json=None, proxies=None, timeout=None):  # noqa: A002
        calls.append({"url": url, "headers": headers, "json": json, "proxies": proxies})
        if len(calls) == 1:
            return _FakeResponse(
                {"error": {"message": "response_format json_object is not supported"}},
                status_code=400,
            )
        task_json = {
            "title": "Проверить отчёт",
            "description": "На скриншоте не сходятся суммы.",
            "checklist": [],
            "deadline_iso": None,
            "priority": "normal",
            "tags": ["#отчёт"],
        }
        return _FakeResponse(
            {
                "choices": [
                    {
                        "message": {
                            "content": f"Вот результат:\n```json\n{__import__('json').dumps(task_json, ensure_ascii=False)}\n```"
                        }
                    }
                ]
            },
            status_code=200,
        )

    session = MagicMock(spec=requests.Session)
    session.post.side_effect = fake_post

    draft = ai_analyzer._analyze_with_openai_compat(
        img,
        cfg,
        "срочно",
        datetime(2026, 12, 23, 12, 0),
        session=session,
    )
    assert len(calls) == 2
    assert calls[0]["url"] == "https://vibecode.bitrix24.tech/v1/chat/completions"
    assert calls[0]["headers"]["X-Api-Key"] == "vibe_secret"
    assert calls[0]["headers"]["Authorization"] == "Bearer vibe_secret"
    assert calls[0]["proxies"] == {"http": "http://127.0.0.1:8888", "https": "http://127.0.0.1:8888"}
    assert "response_format" in calls[0]["json"]
    assert "response_format" not in calls[1]["json"]
    assert draft.title == "Проверить отчёт"
    assert draft.tags == ["отчёт"]


def test_list_openai_models() -> None:
    session = MagicMock(spec=requests.Session)
    session.get.return_value = _FakeResponse(
        {"data": [{"id": "gpt-4o"}, {"id": "claude-sonnet"}, {"id": "gpt-4o"}]},
        status_code=200,
    )
    models = ai_analyzer.list_openai_models("https://api.proxyapi.ru/openai/v1/", "sk-123", session=session)
    assert models == ["claude-sonnet", "gpt-4o"]
    called_url = session.get.call_args[0][0]
    assert called_url == "https://api.proxyapi.ru/openai/v1/models"


# --- bitrix_webhook.py ---

def test_parse_webhook_url_strips_profile_json() -> None:
    info = bitrix_webhook.parse_webhook_url(
        "https://portal.bitrix24.example/rest/42/secretTOKEN/profile.json"
    )
    assert info.portal_origin == "https://portal.bitrix24.example"
    assert info.user_id == 42
    assert info.base_url == "https://portal.bitrix24.example/rest/42/secretTOKEN/"

    with pytest.raises(bitrix_webhook.BitrixError):
        bitrix_webhook.parse_webhook_url("https://example.ru/invalid")


def test_bitrix_create_task_one_step_upload_with_n_prefix() -> None:
    session = MagicMock(spec=requests.Session)
    captured: list[tuple[str, dict]] = []

    def fake_post(url: str, json=None, files=None, timeout=None):  # noqa: A002
        captured.append((url, json or {}))
        if url.endswith("/disk.storage.getList.json"):
            return _FakeResponse({"result": [{"ID": "10", "ENTITY_TYPE": "user"}]})
        if url.endswith("/disk.storage.getChildren.json"):
            return _FakeResponse({"result": [{"ID": "20", "NAME": "Скриншоты для задач", "TYPE": "folder"}]})
        if url.endswith("/disk.folder.uploadFile.json"):
            return _FakeResponse({"result": {"ID": 6687, "FILE_ID": 28073}})
        if url.endswith("/tasks.task.add.json"):
            return _FakeResponse({"result": {"task": {"id": "777"}}})
        raise AssertionError(f"Unexpected URL: {url}")

    session.post.side_effect = fake_post

    client = bitrix_webhook.BitrixWebhookClient(
        "https://portal.bitrix24.example/rest/5/abc/profile.json",
        session=session,
    )
    cfg = config.AppConfig(
        bitrix_webhook_url="https://portal.bitrix24.example/rest/5/abc/",
        bitrix_group_id="15",
        default_tags="входящие, баг",
    )
    draft = ai_analyzer.TaskDraft(
        title="Тестовая задача",
        description="Описание",
        deadline_iso="2026-12-26T18:00:00",
        priority="high",
        tags=["Баг", "UI"],
    )
    img = image_utils.prepare_image_bytes(_make_png_bytes(), source_name="test.png")

    result = client.create_task(draft, img, cfg, user_comment="важно")
    assert result.task_id == "777"
    assert result.task_url == "https://portal.bitrix24.example/company/personal/user/5/tasks/task/view/777/"
    assert result.warnings == []

    add_calls = [payload for url, payload in captured if url.endswith("/tasks.task.add.json")]
    fields = add_calls[0]["fields"]
    assert fields["UF_TASK_WEBDAV_FILES"] == ["n6687"]
    assert fields["GROUP_ID"] == 15
    assert fields["PRIORITY"] == "2"
    assert fields["DEADLINE"] == "2026-12-26T18:00:00"
    assert fields["TAGS"] == ["входящие", "баг", "UI"]


def test_bitrix_two_step_upload_url() -> None:
    session = MagicMock(spec=requests.Session)

    def fake_post(url: str, json=None, files=None, timeout=None):  # noqa: A002
        if url.endswith("/disk.storage.getList.json"):
            return _FakeResponse({"result": [{"ID": "10", "ENTITY_TYPE": "user"}]})
        if url.endswith("/disk.storage.getChildren.json"):
            return _FakeResponse({"result": []})
        if url.endswith("/disk.storage.addFolder.json"):
            return _FakeResponse({"result": {"ID": "30"}})
        if url.endswith("/disk.folder.uploadFile.json"):
            return _FakeResponse(
                {
                    "result": {
                        "uploadUrl": "https://upload.example.ru/put?token=xyz",
                        "fieldName": "custom_file",
                    }
                }
            )
        if url == "https://upload.example.ru/put?token=xyz":
            assert files is not None and "custom_file" in files
            return _FakeResponse({"result": {"ID": 9001, "FILE_ID": 50001}})
        raise AssertionError(f"Unexpected URL: {url}")

    session.post.side_effect = fake_post
    client = bitrix_webhook.BitrixWebhookClient(
        "https://portal.bitrix24.example/rest/5/abc/",
        session=session,
    )
    img = image_utils.prepare_image_bytes(_make_png_bytes(), source_name="step2.png")
    assert client.upload_screenshot(img, user_id=5) == 9001


def test_bitrix_disk_failure_falls_back_gracefully() -> None:
    session = MagicMock(spec=requests.Session)

    def fake_post(url: str, json=None, files=None, timeout=None):  # noqa: A002
        if url.endswith("/disk.storage.getList.json"):
            return _FakeResponse({"error": "insufficient_scope", "error_description": "No disk"})
        if url.endswith("/tasks.task.add.json"):
            assert "UF_TASK_WEBDAV_FILES" not in (json or {})["fields"]
            return _FakeResponse({"result": {"task": {"id": "888"}}})
        raise AssertionError(f"Unexpected URL: {url}")

    session.post.side_effect = fake_post
    client = bitrix_webhook.BitrixWebhookClient(
        "https://portal.bitrix24.example/rest/5/abc/",
        session=session,
    )
    cfg = config.AppConfig(
        bitrix_webhook_url="https://portal.bitrix24.example/rest/5/abc/",
        attach_screenshot=True,
    )
    draft = ai_analyzer.TaskDraft(title="Без файла", description="Текст")
    img = image_utils.prepare_image_bytes(_make_png_bytes())

    result = client.create_task(draft, img, cfg)
    assert result.task_id == "888"
    assert len(result.warnings) == 1
    assert "не удалось прикрепить" in result.warnings[0]


# --- email_sender.py ---

def test_clean_smtp_password_strips_gmail_spaces() -> None:
    assert email_sender.clean_smtp_password("abcd efgh ijkl mnop", "smtp.gmail.com") == "abcdefghijklmnop"
    assert email_sender.clean_smtp_password("my pass", "smtp.yandex.ru") == "my pass"


def test_send_task_email_uses_smtp_ssl() -> None:
    cfg = config.AppConfig(
        delivery_mode="email",
        bitrix_task_email="fwd-test@portal.bitrix24.example",
        smtp_host="smtp.gmail.com",
        smtp_port=465,
        smtp_use_ssl=True,
        smtp_username="user@gmail.com",
        smtp_password="abcd efgh ijkl mnop",
    )
    draft = ai_analyzer.TaskDraft(
        title="Задача по почте",
        description="Детали задачи",
        deadline_iso="2026-12-27T18:00:00",
    )
    img = image_utils.prepare_image_bytes(_make_png_bytes(), source_name="mail.png")

    fake_smtp = MagicMock()
    fake_smtp.__enter__.return_value = fake_smtp
    fake_smtp.__exit__.return_value = False

    with patch.object(email_sender.smtplib, "SMTP_SSL", return_value=fake_smtp) as mock_ssl:
        res = email_sender.send_task_email(draft, img, cfg, user_comment="проверить")

    mock_ssl.assert_called_once()
    fake_smtp.login.assert_called_once_with("user@gmail.com", "abcdefghijklmnop")
    sent_msg = fake_smtp.send_message.call_args[0][0]
    assert sent_msg["To"] == "fwd-test@portal.bitrix24.example"
    assert sent_msg["Subject"] == "Задача по почте"
    assert len(list(sent_msg.iter_attachments())) == 1
    assert res.mode == "email"


# --- updater.py ---

def test_version_parsing_and_comparison() -> None:
    assert updater.parse_version("v1.2.10") == (1, 2, 10)
    assert updater.is_newer_version("v1.2.0", "1.1.9") is True
    assert updater.is_newer_version("1.1.0", "v1.1.0") is False
    assert updater.is_newer_version("1.0.9", "1.1.0") is False


def test_check_for_updates_private_repo_and_asset_api_url() -> None:
    cfg_no_tok = config.AppConfig(update_repo="OlgaKaturkina/bitrix-snap", github_token="")
    sess_404 = MagicMock(spec=requests.Session)
    sess_404.get.return_value = _FakeResponse({"message": "Not Found"}, status_code=404)
    with pytest.raises(updater.UpdateError, match="приватный"):
        updater.check_for_updates(cfg_no_tok, current_version="1.0.0", session=sess_404)

    cfg = config.AppConfig(update_repo="OlgaKaturkina/bitrix-snap", github_token="ghp_ro")
    sess_ok = MagicMock(spec=requests.Session)
    sess_ok.get.return_value = _FakeResponse(
        {
            "tag_name": "v1.2.0",
            "name": "BitrixSnap v1.2.0",
            "body": "Добавлена новая фича",
            "html_url": "https://github.com/OlgaKaturkina/bitrix-snap/releases/tag/v1.2.0",
            "published_at": "2026-12-23T12:00:00Z",
            "zipball_url": "https://api.github.com/repos/OlgaKaturkina/bitrix-snap/zipball/v1.2.0",
            "assets": [
                {
                    "name": "bitrix-snap-windows.zip",
                    "url": "https://api.github.com/repos/OlgaKaturkina/bitrix-snap/releases/assets/99",
                    "browser_download_url": "https://github.com/OlgaKaturkina/bitrix-snap/releases/download/v1.2.0/bitrix-snap-windows.zip",
                }
            ],
        },
        status_code=200,
    )
    info = updater.check_for_updates(cfg, current_version="1.1.0", session=sess_ok)
    assert info.has_update is True
    assert info.latest_version == "1.2.0"
    assert info.is_asset_api is True
    assert info.download_url == "https://api.github.com/repos/OlgaKaturkina/bitrix-snap/releases/assets/99"
    sent_headers = sess_ok.get.call_args[1]["headers"]
    assert sent_headers["Authorization"] == "Bearer ghp_ro"


def test_check_for_updates_public_repo_without_token() -> None:
    cfg = config.AppConfig(update_repo="OlgaKaturkina/bitrix-snap", github_token="")
    sess = MagicMock(spec=requests.Session)
    sess.get.return_value = _FakeResponse(
        {
            "tag_name": "v1.2.0",
            "name": "BitrixSnap v1.2.0",
            "body": "Публичное обновление",
            "html_url": "https://github.com/OlgaKaturkina/bitrix-snap/releases/tag/v1.2.0",
            "published_at": "2026-12-23T12:00:00Z",
            "zipball_url": "https://api.github.com/repos/OlgaKaturkina/bitrix-snap/zipball/v1.2.0",
            "assets": [],
        },
        status_code=200,
    )
    info = updater.check_for_updates(cfg, current_version="1.1.0", session=sess)
    assert info.has_update is True
    assert info.is_asset_api is False
    assert info.download_url == "https://api.github.com/repos/OlgaKaturkina/bitrix-snap/zipball/v1.2.0"
    sent_headers = sess.get.call_args[1]["headers"]
    assert "Authorization" not in sent_headers


def test_download_stage_and_copy_preserves_protected_dirs(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "requirements.txt").write_text("requests>=2.32.0\n", encoding="utf-8")
    (app_dir / "config.json").write_text('{"secret": "keep"}', encoding="utf-8")
    (app_dir / ".venv").mkdir()
    (app_dir / ".venv" / "marker.txt").write_text("keep-venv", encoding="utf-8")

    # Имитируем GitHub zipball с вложенной папкой-хешем
    zip_bytes = _make_zip_bytes(
        {
            "OlgaKaturkina-bitrix-snap-abc123/app.py": b"print('v2')\n",
            "OlgaKaturkina-bitrix-snap-abc123/bitrix_snap/__init__.py": b"__version__ = '2.0.0'\n",
            "OlgaKaturkina-bitrix-snap-abc123/requirements.txt": b"requests>=2.32.0\nhttpx>=0.28\n",
            "OlgaKaturkina-bitrix-snap-abc123/config.json": b'{"secret": "overwrite-attempt"}',
            "OlgaKaturkina-bitrix-snap-abc123/.venv/bad.txt": b"should-not-copy",
        }
    )

    session = MagicMock(spec=requests.Session)
    session.get.return_value = _FakeResponse(status_code=200, content=zip_bytes)

    info = updater.UpdateInfo(
        current_version=__version__,
        latest_version="2.0.0",
        has_update=True,
        release_name="v2.0.0",
        release_notes="",
        html_url="",
        download_url="https://api.github.com/repos/OlgaKaturkina/bitrix-snap/releases/assets/1",
        is_asset_api=True,
        asset_name="bitrix-snap-windows.zip",
        published_at="",
    )
    cfg = config.AppConfig(github_token="ghp_ro")

    staged = updater.download_and_stage_update(info, cfg, app_dir=app_dir, session=session)
    assert staged.requirements_changed is True
    assert session.get.call_args[1]["headers"]["Accept"] == "application/octet-stream"

    copied = updater.copy_update_files(staged.source_root, app_dir)
    assert "app.py" in copied
    assert "bitrix_snap/__init__.py" in copied
    assert "config.json" not in copied
    assert (app_dir / "config.json").read_text(encoding="utf-8") == '{"secret": "keep"}'
    assert (app_dir / ".venv" / "marker.txt").read_text(encoding="utf-8") == "keep-venv"
    assert not (app_dir / ".venv" / "bad.txt").exists()

    script = updater.build_windows_updater_script(
        staged.source_root, app_dir, pid=1234, requirements_changed=True, staging_dir=staged.staging_dir
    )
    assert "'.venv', '.git', '__pycache__', '.pytest_cache', 'config.json'" in script
    assert "pip install" in script
    assert "Задачник.lnk" in script
    assert "zadachnik.ico" in script
    assert "BitrixSnap.lnk" in script
    assert "BitrixSnap.vbs" in script


# --- pipeline.py ---

def test_pipeline_dispatches_webhook_and_email() -> None:
    img = image_utils.prepare_image_bytes(_make_png_bytes())
    draft = ai_analyzer.TaskDraft(title="Из пайплайна", description="Описание")
    progress_log: list[str] = []

    cfg_wh = config.AppConfig(
        delivery_mode="webhook",
        gemini_api_key="k",
        bitrix_webhook_url="https://portal.bitrix24.example/rest/1/sec/",
    )
    expected_wh = pipeline.TaskResult(title="Из пайплайна", description="Описание", mode="webhook", task_id="12")
    with (
        patch.object(pipeline, "analyze_screenshot", return_value=draft),
        patch.object(pipeline.BitrixWebhookClient, "list_active_tasks", return_value=[]),
        patch.object(pipeline.BitrixWebhookClient, "upload_screenshot", return_value=555) as mock_upload,
        patch.object(pipeline.BitrixWebhookClient, "create_task", return_value=expected_wh) as mock_create,
    ):
        res_wh = pipeline.process_screenshot_to_task(img, cfg_wh, on_progress=progress_log.append)
    assert res_wh.task_id == "12"
    assert len(progress_log) == 2
    assert mock_upload.call_count == 1
    assert mock_create.call_args.kwargs["preuploaded_disk_file_id"] == 555
    assert mock_create.call_args.kwargs["skip_upload"] is True
    assert res_wh.timings is not None
    assert res_wh.timings.parallel_disk is True
    assert res_wh.timings.disk_sec is not None

    cfg_em = config.AppConfig(
        delivery_mode="email",
        gemini_api_key="k",
        bitrix_task_email="fwd-test@portal.bitrix24.example",
        smtp_username="user@gmail.com",
        smtp_password="secret",
    )
    expected_em = pipeline.TaskResult(title="Из пайплайна", description="Описание", mode="email")
    with (
        patch.object(pipeline, "analyze_screenshot", return_value=draft),
        patch.object(pipeline, "send_task_email", return_value=expected_em),
    ):
        res_em = pipeline.process_screenshot_to_task(img, cfg_em)
    assert res_em.mode == "email"
    assert res_em.timings is not None
    assert res_em.timings.email_sec is not None


# --- v1.2.0: Задачник branding, assets, theme, win_integration ---

def test_branding_and_icon_assets() -> None:
    assert APP_NAME == "Задачник"
    assert APP_ID == "OlgaKaturkina.Zadachnik.App.1"
    assert __version__ == "1.4.0"

    headers = updater._github_headers("", __version__)
    assert headers["User-Agent"] == "Zadachnik/1.4.0"

    png_path = PROJECT_ROOT / "assets" / "zadachnik.png"
    ico_path = PROJECT_ROOT / "assets" / "zadachnik.ico"
    assert png_path.is_file()
    assert ico_path.is_file()

    with Image.open(png_path) as png_img:
        assert png_img.size == (256, 256)

    with Image.open(ico_path) as ico_img:
        sizes = ico_img.info.get("sizes") or set()
        for expected_size in ((16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)):
            assert expected_size in sizes


def test_v12_config_defaults_and_legacy_config_path(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = config.AppConfig()
    assert cfg.theme_mode == "system"
    assert cfg.layout_version == 1
    assert cfg.always_on_top is False

    monkeypatch.delenv("BITRIXSNAP_CONFIG_PATH", raising=False)
    default_path = config.get_config_path()
    assert default_path.name == "config.json"
    assert default_path.parent.name.lower() == "bitrixsnap"


def test_theme_resolution_and_fluent_stylesheet() -> None:
    assert theme.resolve_is_dark("dark", qt_dark=False) is True
    assert theme.resolve_is_dark("light", qt_dark=True) is False
    assert theme.resolve_is_dark("system", qt_dark=True) is True
    assert theme.resolve_is_dark("system", qt_dark=False) is False

    with patch.object(theme, "detect_windows_dark_mode", return_value=True):
        assert theme.resolve_is_dark("system", qt_dark=None) is True
    with patch.object(theme, "detect_windows_dark_mode", return_value=False):
        assert theme.resolve_is_dark("system", qt_dark=None) is False
    with patch.object(theme, "detect_windows_dark_mode", return_value=None):
        assert theme.resolve_is_dark("system", qt_dark=None) is False

    for palette in (theme.LIGHT_PALETTE, theme.DARK_PALETTE):
        qss = theme.build_stylesheet(palette)
        assert "#recentScroll" in qss
        assert "#recentViewport" in qss
        assert "#recentContainer" in qss
        assert "background-color: transparent;" in qss
        assert "QComboBox QAbstractItemView" in qss
        assert "QMenu" in qss
        assert "opacity:" not in qss
        assert "top: -1px;" not in qss
        assert "margin-top: 8px;" in qss
        assert "QTabBar::tab:selected" in qss


def test_build_shortcut_powershell_script(tmp_path: Path) -> None:
    script = win_integration.build_shortcut_powershell_script(tmp_path / "Задачник", remove_legacy=True)
    assert "Задачник.lnk" in script
    assert "zadachnik.ico" in script
    assert "BitrixSnap.lnk" in script
    assert "Remove-Item" in script

    script_keep = win_integration.build_shortcut_powershell_script(tmp_path, remove_legacy=False)
    assert "Задачник.lnk" in script_keep
    assert "Remove-Item" not in script_keep


def test_build_shortcut_vbs_script(tmp_path: Path) -> None:
    script = win_integration.build_shortcut_vbs_script(tmp_path / "Задачник", remove_legacy=True)
    assert "Задачник.lnk" in script
    assert "zadachnik.ico" in script
    assert "BitrixSnap.lnk" in script
    assert "DeleteFile" in script

    script_keep = win_integration.build_shortcut_vbs_script(tmp_path, remove_legacy=False)
    assert "Задачник.lnk" in script_keep
    assert "DeleteFile" not in script_keep


def test_updater_401_retries_anonymously_for_public_repo(tmp_path: Path) -> None:
    cfg = config.AppConfig(update_repo="OlgaKaturkina/bitrix-snap", github_token="expired_tok")

    # 1. check_for_updates retries without Authorization on 401
    sess_check = MagicMock(spec=requests.Session)
    sess_check.get.side_effect = [
        _FakeResponse({"message": "Bad credentials"}, status_code=401),
        _FakeResponse(
            {
                "tag_name": "v1.2.1",
                "name": "Задачник v1.2.1",
                "body": "Фикс",
                "html_url": "https://github.com/OlgaKaturkina/bitrix-snap/releases/tag/v1.2.1",
                "published_at": "2026-12-23T15:00:00Z",
                "zipball_url": "https://api.github.com/repos/OlgaKaturkina/bitrix-snap/zipball/v1.2.1",
                "assets": [],
            },
            status_code=200,
        ),
    ]
    info = updater.check_for_updates(cfg, current_version="1.1.0", session=sess_check)
    assert info.has_update is True
    assert sess_check.get.call_count == 2
    assert "Authorization" in sess_check.get.call_args_list[0][1]["headers"]
    assert "Authorization" not in sess_check.get.call_args_list[1][1]["headers"]

    # 2. If retry also fails (e.g. private repo), preserve 401 error message
    sess_priv = MagicMock(spec=requests.Session)
    sess_priv.get.side_effect = [
        _FakeResponse({"message": "Bad credentials"}, status_code=401),
        _FakeResponse({"message": "Not Found"}, status_code=404),
    ]
    with pytest.raises(updater.UpdateError, match="401"):
        updater.check_for_updates(cfg, current_version="1.1.0", session=sess_priv)

    # 3. download_and_stage_update retries anonymously on 401
    zip_bytes = _make_zip_bytes(
        {
            "OlgaKaturkina-bitrix-snap-abc/app.py": b"print('ok')\n",
            "OlgaKaturkina-bitrix-snap-abc/bitrix_snap/__init__.py": b"__version__ = '1.2.1'\n",
            "OlgaKaturkina-bitrix-snap-abc/requirements.txt": b"requests>=2.32.0\n",
        }
    )
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "requirements.txt").write_text("requests>=2.32.0\n", encoding="utf-8")

    sess_dl = MagicMock(spec=requests.Session)
    sess_dl.get.side_effect = [
        _FakeResponse({"message": "Bad credentials"}, status_code=401),
        _FakeResponse(status_code=200, content=zip_bytes),
    ]
    staged = updater.download_and_stage_update(info, cfg, app_dir=app_dir, session=sess_dl)
    assert staged.version == "1.2.1"
    assert sess_dl.get.call_count == 2
    assert "Authorization" in sess_dl.get.call_args_list[0][1]["headers"]
    assert "Authorization" not in sess_dl.get.call_args_list[1][1]["headers"]
    updater.shutil.rmtree(staged.staging_dir, ignore_errors=True)


def test_python_updater_script_compiles_executes_and_avoids_detached_process(tmp_path: Path) -> None:
    staging_dir = tmp_path / "staging"
    source_root = staging_dir / "extracted" / "repo-abc"
    app_dir = tmp_path / "app"
    log_path = tmp_path / "logs" / "update.log"

    (source_root / "bitrix_snap").mkdir(parents=True)
    (source_root / "app.py").write_text("print('updated')\n", encoding="utf-8")
    (source_root / "bitrix_snap" / "__init__.py").write_text("__version__ = '1.2.1'\n", encoding="utf-8")
    (source_root / "config.json").write_text('{"bad": true}', encoding="utf-8")
    (source_root / ".venv" / "x").mkdir(parents=True)
    (source_root / ".venv" / "x" / "skip.txt").write_text("no", encoding="utf-8")

    (app_dir / "bitrix_snap" / "__pycache__").mkdir(parents=True)
    (app_dir / "bitrix_snap" / "__pycache__" / "old.pyc").write_bytes(b"stale")
    (app_dir / "config.json").write_text('{"keep": true}', encoding="utf-8")
    (app_dir / ".venv").mkdir()
    (app_dir / ".venv" / "ok.txt").write_text("keep", encoding="utf-8")

    script = updater.build_windows_python_updater_script(
        source_root=source_root,
        app_dir=app_dir,
        pid=0,
        requirements_changed=False,
        staging_dir=staging_dir,
        log_path=log_path,
    )
    compiled = compile(script, "<apply_update.py>", "exec")
    for token in (".venv", ".git", "config.json", "pythonw.exe", "app.py", "create_or_update_desktop_shortcut", "MessageBoxW", "update.log"):
        assert token in script

    # Execute generated script with mocked Popen to verify file copy, stale pyc cleanup, protection, and log
    ns: dict = {}
    with patch("subprocess.Popen") as mock_popen:
        exec(compiled, ns)
        exit_code = ns["main"]()

    assert exit_code == 0
    assert (app_dir / "app.py").read_text(encoding="utf-8") == "print('updated')\n"
    assert (app_dir / "config.json").read_text(encoding="utf-8") == '{"keep": true}'
    assert (app_dir / ".venv" / "ok.txt").read_text(encoding="utf-8") == "keep"
    assert not (app_dir / ".venv" / "x").exists()
    assert not (app_dir / "bitrix_snap" / "__pycache__" / "old.pyc").exists()
    assert mock_popen.call_count == 1
    assert log_path.is_file()
    assert "Скопировано файлов: 2" in log_path.read_text(encoding="utf-8")

    # Verify launch_windows_updater writes apply_update.py and never uses DETACHED_PROCESS or powershell
    staging_dir2 = tmp_path / "staging2"
    staging_dir2.mkdir()
    staged = updater.StagedUpdate(
        staging_dir=staging_dir2,
        source_root=staging_dir2,
        requirements_changed=False,
        version="1.2.1",
    )
    with patch.object(updater.subprocess, "Popen") as mock_launch:
        script_path = updater.launch_windows_updater(staged, app_dir=app_dir, pid=4321)

    assert script_path == staging_dir2 / "apply_update.py"
    assert script_path.is_file()
    launched_cmd = mock_launch.call_args[0][0]
    launched_kwargs = mock_launch.call_args[1]
    assert "powershell" not in str(launched_cmd).lower()
    assert launched_cmd[1] == str(script_path)
    detached_flag = getattr(updater.subprocess, "DETACHED_PROCESS", 0x00000008)
    assert (launched_kwargs.get("creationflags", 0) & detached_flag) == 0
    assert launched_kwargs["close_fds"] is True


# --- v1.3.0: Parallel upload, Disk cache/keep-alive, fast images, timings ---

def test_pipeline_runs_ai_and_disk_upload_in_parallel() -> None:
    import threading

    barrier = threading.Barrier(2, timeout=3.0)
    img = image_utils.prepare_image_bytes(_make_png_bytes())
    draft = ai_analyzer.TaskDraft(title="Параллельная задача", description="Текст")
    cfg = config.AppConfig(
        delivery_mode="webhook",
        gemini_api_key="k",
        bitrix_webhook_url="https://portal.bitrix24.example/rest/1/sec/",
        attach_screenshot=True,
    )

    def fake_ai(image, config, user_comment="", existing_tasks=None):  # noqa: A002
        barrier.wait()
        return draft

    def fake_upload(self, image, user_id, folder_name=""):
        barrier.wait()
        return 777

    expected = pipeline.TaskResult(
        title="Параллельная задача",
        description="Текст",
        mode="webhook",
        task_id="42",
    )
    with (
        patch.object(pipeline, "analyze_screenshot", side_effect=fake_ai),
        patch.object(pipeline.BitrixWebhookClient, "list_active_tasks", return_value=[]),
        patch.object(pipeline.BitrixWebhookClient, "upload_screenshot", autospec=True, side_effect=fake_upload),
        patch.object(pipeline.BitrixWebhookClient, "create_task", return_value=expected) as mock_create,
    ):
        res = pipeline.process_screenshot_to_task(img, cfg)

    assert res.task_id == "42"
    assert mock_create.call_args.kwargs["preuploaded_disk_file_id"] == 777
    assert mock_create.call_args.kwargs["skip_upload"] is True
    assert res.timings is not None
    assert res.timings.parallel_disk is True
    assert res.timings.disk_sec is not None

    # Graceful fallback warning when parallel Disk upload fails
    def fake_upload_fail(self, image, user_id, folder_name=""):
        raise bitrix_webhook.BitrixError("Диск недоступен")

    with (
        patch.object(pipeline, "analyze_screenshot", return_value=draft),
        patch.object(pipeline.BitrixWebhookClient, "list_active_tasks", return_value=[]),
        patch.object(pipeline.BitrixWebhookClient, "upload_screenshot", autospec=True, side_effect=fake_upload_fail),
        patch.object(pipeline.BitrixWebhookClient, "create_task", return_value=expected) as mock_create2,
    ):
        res2 = pipeline.process_screenshot_to_task(img, cfg)

    assert res2.task_id == "42"
    assert mock_create2.call_args.kwargs["preuploaded_disk_file_id"] is None
    assert mock_create2.call_args.kwargs["skip_upload"] is True
    warns = mock_create2.call_args.kwargs["extra_warnings"]
    assert len(warns) == 1 and "Диск недоступен" in warns[0]


def test_bitrix_disk_cache_reuses_ids_and_invalidates_on_error() -> None:
    bitrix_webhook.clear_disk_cache()
    try:
        # Shared keep-alive session for the same portal
        c1 = bitrix_webhook.BitrixWebhookClient("https://cache.bitrix24.example/rest/9/tok/")
        c2 = bitrix_webhook.BitrixWebhookClient("https://cache.bitrix24.example/rest/9/tok/")
        assert c1.session is c2.session

        calls: list[str] = []
        folder_fail_once = {"failed": False}

        def fake_post(url: str, json=None, files=None, timeout=None):  # noqa: A002
            method = url.rsplit("/", 1)[-1]
            calls.append(method)
            if method == "disk.storage.getList.json":
                return _FakeResponse({"result": [{"ID": "11", "ENTITY_TYPE": "user"}]})
            if method == "disk.storage.getChildren.json":
                return _FakeResponse({"result": [{"ID": "22", "NAME": "Скриншоты для задач", "TYPE": "folder"}]})
            if method == "disk.folder.uploadFile.json":
                if (json or {}).get("id") == 22 and not folder_fail_once["failed"] and len(calls) > 4:
                    folder_fail_once["failed"] = True
                    return _FakeResponse({"error": "ERROR_NOT_FOUND", "error_description": "Folder deleted"})
                return _FakeResponse({"result": {"ID": 5001}})
            raise AssertionError(f"Unexpected method: {method}")

        session = MagicMock(spec=requests.Session)
        session.post.side_effect = fake_post
        client = bitrix_webhook.BitrixWebhookClient(
            "https://cache.bitrix24.example/rest/9/tok/",
            session=session,
            use_cache=True,
        )
        img = image_utils.prepare_image_bytes(_make_png_bytes(), source_name="c.png")

        # 1st upload resolves storage & folder and caches them
        assert client.upload_screenshot(img, user_id=9, folder_name="Скриншоты для задач") == 5001
        assert calls == ["disk.storage.getList.json", "disk.storage.getChildren.json", "disk.folder.uploadFile.json"]

        # 2nd upload hits cache — only 1 HTTP call
        calls.clear()
        assert client.upload_screenshot(img, user_id=9, folder_name="Скриншоты для задач") == 5001
        assert calls == ["disk.folder.uploadFile.json"]

        # 3rd upload simulates deleted folder -> invalidates cache, refreshes storage/folder, retries folder upload
        calls.clear()
        folder_fail_once["failed"] = False
        seq = [
            _FakeResponse({"error": "ERROR_NOT_FOUND", "error_description": "Folder deleted"}),
            _FakeResponse({"result": [{"ID": "11", "ENTITY_TYPE": "user"}]}),
            _FakeResponse({"result": [{"ID": "33", "NAME": "Скриншоты для задач", "TYPE": "folder"}]}),
            _FakeResponse({"result": {"ID": 5002}}),
        ]
        session.post.side_effect = lambda url, json=None, files=None, timeout=None: (calls.append(url.rsplit("/", 1)[-1]), seq.pop(0))[1]
        assert client.upload_screenshot(img, user_id=9, folder_name="Скриншоты для задач") == 5002
        assert calls == [
            "disk.folder.uploadFile.json",
            "disk.storage.getList.json",
            "disk.storage.getChildren.json",
            "disk.folder.uploadFile.json",
        ]
    finally:
        bitrix_webhook.clear_disk_cache()


def test_prepare_image_passthrough_png_and_raw_rgb_stride() -> None:
    # Suitable PNG is passed through byte-for-byte without re-encoding
    raw_png = _make_png_bytes(width=120, height=80, color=(12, 34, 56))
    prepared = image_utils.prepare_image_bytes(raw_png, source_name="screen.png")
    assert prepared.data == raw_png
    assert prepared.mime_type == "image/png"
    assert prepared.width == 120 and prepared.height == 80

    # Odd width (101x73) with 4-byte padded stride decodes accurately
    w, h = 101, 73
    stride = ((w * 3 + 3) // 4) * 4
    rows = []
    for y in range(h):
        row = bytes([(x % 256, y % 256, 77)[i] for x in range(w) for i in range(3)])
        rows.append(row + b"\x00" * (stride - w * 3))
    raw_rgb = b"".join(rows)
    from_raw = image_utils.prepare_raw_rgb_image(raw_rgb, width=w, height=h, stride=stride, source_name="clip.png")
    assert from_raw.mime_type == "image/png"
    assert from_raw.width == w and from_raw.height == h
    with Image.open(io.BytesIO(from_raw.data)) as decoded:
        assert decoded.getpixel((100, 72)) == (100, 72, 77)


def test_stage_timings_format_short() -> None:
    t_par = pipeline.StageTimings(total_sec=2.4, ai_sec=1.9, disk_sec=0.8, task_sec=0.5, parallel_disk=True)
    assert t_par.format_short() == "2.4 с (AI 1.9 с • Диск 0.8 с пар. • Задача 0.5 с)"

    t_no_attach = pipeline.StageTimings(total_sec=2.0, ai_sec=1.5, task_sec=0.5, parallel_disk=False)
    assert t_no_attach.format_short() == "2.0 с (AI 1.5 с • Задача 0.5 с)"

    t_email = pipeline.StageTimings(total_sec=3.1, ai_sec=2.0, email_sec=1.1)
    assert t_email.format_short() == "3.1 с (AI 2.0 с • Почта 1.1 с)"


# --- v1.4.0: AI-driven automatic task linking ---

def test_bitrix_list_active_tasks_cache_and_remember() -> None:
    bitrix_webhook.clear_tasks_cache()
    try:
        calls: list[dict] = []

        def fake_post(url: str, json=None, files=None, timeout=None):  # noqa: A002
            calls.append({"url": url, "json": json or {}})
            if len(calls) == 1:
                return _FakeResponse({"error": "ERROR_CORE", "error_description": "Bad filter"})
            return _FakeResponse(
                {
                    "result": {
                        "tasks": [
                            {
                                "id": "62221",
                                "title": "Настроить доступ ОТиЗ",
                                "parentId": "0",
                                "groupId": "7",
                                "status": "3",
                                "description": "[B]Важно[/B] проверить права доступа.",
                            },
                            {
                                "ID": "62220",
                                "TITLE": "Закрытая задача",
                                "STATUS": "5",
                            },
                            {
                                "id": "62219",
                                "title": "Доработка формы",
                                "parentId": "62221",
                                "status": "2",
                            },
                        ]
                    }
                }
            )

        session = MagicMock(spec=requests.Session)
        session.post.side_effect = fake_post
        client = bitrix_webhook.BitrixWebhookClient(
            "https://tasks.bitrix24.example/rest/5/tok/",
            session=session,
            use_cache=True,
        )

        # Fallback strips closed task 62220, parses both camelCase & UPPERCASE, strips BBCode
        tasks = client.list_active_tasks(limit=20)
        assert len(calls) == 2
        assert [t.task_id for t in tasks] == [62221, 62219]
        assert tasks[0].description_snippet == "Важно проверить права доступа."
        assert tasks[1].parent_id == 62221

        # Second call hits TTL cache (no new HTTP requests)
        cached = client.list_active_tasks(limit=20)
        assert len(calls) == 2
        assert [t.task_id for t in cached] == [62221, 62219]

        # remember_created_task prepends immediately to cache
        client.remember_created_task(bitrix_webhook.ExistingTask(task_id=62230, title="Новая задача"))
        updated = client.list_active_tasks(limit=20)
        assert len(calls) == 2
        assert [t.task_id for t in updated] == [62230, 62221, 62219]
    finally:
        bitrix_webhook.clear_tasks_cache()


def test_bitrix_create_task_subtask_related_and_parent_fallback() -> None:
    cfg = config.AppConfig(
        bitrix_webhook_url="https://rel.bitrix24.example/rest/5/tok/",
        attach_screenshot=False,
    )
    existing = [bitrix_webhook.ExistingTask(task_id=62221, title="Базовая задача ОТиЗ")]

    # 1. Subtask -> PARENT_ID
    captured: list[dict] = []
    sess_sub = MagicMock(spec=requests.Session)
    sess_sub.post.side_effect = lambda url, json=None, files=None, timeout=None: (
        captured.append(json or {}),
        _FakeResponse({"result": {"task": {"id": "7001"}}}),
    )[1]
    c_sub = bitrix_webhook.BitrixWebhookClient(cfg.bitrix_webhook_url, session=sess_sub)
    draft_sub = ai_analyzer.TaskDraft(
        title="Добавить роль",
        description="Шаг",
        relation_type="subtask",
        relation_task_id=62221,
        relation_reason="Подпункт настройки доступа",
    )
    res_sub = c_sub.create_task(draft_sub, None, cfg, existing_tasks=existing)
    assert captured[0]["fields"]["PARENT_ID"] == 62221
    assert "DEPENDS_ON" not in captured[0]["fields"]
    assert res_sub.relation_type == "subtask"
    assert res_sub.relation_task_id == 62221
    assert res_sub.relation_task_title == "Базовая задача ОТиЗ"
    assert res_sub.relation_task_url is not None and "/62221/" in res_sub.relation_task_url

    # 2. Related -> DEPENDS_ON
    captured.clear()
    sess_rel = MagicMock(spec=requests.Session)
    sess_rel.post.side_effect = lambda url, json=None, files=None, timeout=None: (
        captured.append(json or {}),
        _FakeResponse({"result": {"task": {"id": "7002"}}}),
    )[1]
    c_rel = bitrix_webhook.BitrixWebhookClient(cfg.bitrix_webhook_url, session=sess_rel)
    draft_rel = ai_analyzer.TaskDraft(
        title="Проверить уведомления",
        description="Связанная",
        relation_type="related",
        relation_task_id=62221,
        relation_reason="Та же заявка",
    )
    res_rel = c_rel.create_task(draft_rel, None, cfg, existing_tasks=existing)
    assert captured[0]["fields"]["DEPENDS_ON"] == [62221]
    assert "PARENT_ID" not in captured[0]["fields"]
    assert res_rel.relation_type == "related"
    assert res_rel.relation_task_id == 62221

    # 3. Invalid PARENT_ID error -> retries without PARENT_ID and records warning
    captured.clear()
    responses = [
        _FakeResponse({"error": "ERROR_CORE", "error_description": "Parent not found"}),
        _FakeResponse({"result": {"task": {"id": "7003"}}}),
    ]
    sess_fb = MagicMock(spec=requests.Session)
    sess_fb.post.side_effect = lambda url, json=None, files=None, timeout=None: (
        captured.append({"fields": dict((json or {}).get("fields", {}))}),
        responses.pop(0),
    )[1]
    c_fb = bitrix_webhook.BitrixWebhookClient(cfg.bitrix_webhook_url, session=sess_fb)
    res_fb = c_fb.create_task(draft_sub, None, cfg, existing_tasks=existing)
    assert len(captured) == 2
    assert captured[0]["fields"]["PARENT_ID"] == 62221
    assert "PARENT_ID" not in captured[1]["fields"]
    assert res_fb.task_id == "7003"
    assert res_fb.relation_type == "new"
    assert res_fb.relation_task_id is None
    assert len(res_fb.warnings) == 1 and "#62221" in res_fb.warnings[0]


def test_ai_analyzer_relation_validation_and_prompt_context() -> None:
    existing = [
        bitrix_webhook.ExistingTask(
            task_id=62221,
            title="Настроить доступ ОТиЗ",
            description_snippet="СОТ/КОТ",
        )
    ]
    explicit_ids = ai_analyzer._extract_explicit_task_ids(
        "Продолжение к #99911 и https://b24.example/company/personal/user/5/tasks/task/view/88822/"
    )
    assert explicit_ids == {99911, 88822}

    block = ai_analyzer._format_existing_tasks_block(existing)
    assert "#62221: Настроить доступ ОТиЗ — СОТ/КОТ" in block

    # Rejects hallucinated ID not in allowed set
    bad = ai_analyzer.TaskDraft(
        title="Тест",
        description="Описание",
        relation_type="subtask",
        relation_task_id=123456,
        relation_reason="выдумано",
    )
    norm_bad = ai_analyzer._normalize_draft(bad, allowed_task_ids={62221})
    assert norm_bad.relation_type == "new"
    assert norm_bad.relation_task_id is None
    assert norm_bad.relation_reason is None

    # Accepts valid ID and coerces string ID from OpenAI-compat JSON
    coerced = ai_analyzer._coerce_raw_relation_fields(
        {
            "title": "Подзадача",
            "description": "Детали",
            "relation_type": "SUBTASK",
            "relation_task_id": "#62221",
            "relation_reason": "Часть задачи",
        }
    )
    valid = ai_analyzer.TaskDraft.model_validate(coerced)
    norm_ok = ai_analyzer._normalize_draft(valid, allowed_task_ids={62221})
    assert norm_ok.relation_type == "subtask"
    assert norm_ok.relation_task_id == 62221
    assert norm_ok.relation_reason == "Часть задачи"

    # Gemini prompt includes task list when existing_tasks passed
    img = image_utils.prepare_image_bytes(_make_png_bytes())
    cfg = config.AppConfig(ai_provider="gemini", gemini_api_key="test-key")
    fake_interaction = SimpleNamespace(
        output_text=json.dumps(
            {
                "title": "Добавить группу",
                "description": "В рамках задачи",
                "relation_type": "subtask",
                "relation_task_id": 62221,
                "relation_reason": "Тот же модуль ОТиЗ",
            },
            ensure_ascii=False,
        )
    )
    fake_client = MagicMock()
    fake_client.__enter__.return_value = fake_client
    fake_client.__exit__.return_value = False
    fake_client.interactions.create.return_value = fake_interaction
    with patch.object(ai_analyzer.genai, "Client", return_value=fake_client):
        draft = ai_analyzer.analyze_screenshot(img, cfg, existing_tasks=existing)

    sent_prompt = fake_client.interactions.create.call_args.kwargs["input"][0]["text"]
    assert "#62221: Настроить доступ ОТиЗ" in sent_prompt
    assert draft.relation_type == "subtask"
    assert draft.relation_task_id == 62221


def test_pipeline_auto_link_end_to_end() -> None:
    img = image_utils.prepare_image_bytes(_make_png_bytes())
    existing = [bitrix_webhook.ExistingTask(task_id=62221, title="Базовая задача")]
    draft = ai_analyzer.TaskDraft(
        title="Подшаг",
        description="Описание",
        relation_type="subtask",
        relation_task_id=62221,
        relation_reason="Прямое продолжение",
    )
    cfg = config.AppConfig(
        delivery_mode="webhook",
        gemini_api_key="k",
        bitrix_webhook_url="https://portal.bitrix24.example/rest/1/sec/",
        attach_screenshot=True,
        auto_link_tasks=True,
    )
    expected = pipeline.TaskResult(
        title="Подшаг",
        description="Описание",
        mode="webhook",
        task_id="62299",
        relation_type="subtask",
        relation_task_id=62221,
        relation_task_title="Базовая задача",
        relation_reason="Прямое продолжение",
    )
    with (
        patch.object(pipeline.BitrixWebhookClient, "list_active_tasks", return_value=existing) as mock_list,
        patch.object(pipeline.BitrixWebhookClient, "upload_screenshot", return_value=111),
        patch.object(pipeline, "analyze_screenshot", return_value=draft) as mock_ai,
        patch.object(pipeline.BitrixWebhookClient, "create_task", return_value=expected) as mock_create,
    ):
        res = pipeline.process_screenshot_to_task(img, cfg)

    assert mock_list.call_count == 1
    assert mock_ai.call_args.kwargs["existing_tasks"] == existing
    assert mock_create.call_args.kwargs["existing_tasks"] == existing
    assert res.relation_type == "subtask"
    assert res.relation_task_id == 62221
    assert res.timings is not None and res.timings.tasks_sec is not None




