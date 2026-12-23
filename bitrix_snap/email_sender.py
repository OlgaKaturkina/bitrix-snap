"""Резервная отправка задач в Битрикс24 через SMTP (Gmail с паролем приложения)."""

from __future__ import annotations

import smtplib
import socket
import ssl
from email.message import EmailMessage
from typing import TYPE_CHECKING, Optional

from .ai_analyzer import TaskDraft, format_description_for_bitrix
from .config import AppConfig
from .image_utils import PreparedImage

if TYPE_CHECKING:
    from .pipeline import TaskResult


class EmailSendError(Exception):
    """Ошибка отправки письма через SMTP."""


def clean_smtp_password(password: str, smtp_host: str) -> str:
    """Убирает пробелы из 16-значного пароля приложения Gmail."""
    raw = (password or "").strip()
    if (smtp_host or "").strip().lower() == "smtp.gmail.com":
        return raw.replace(" ", "")
    return raw


def build_task_email(
    draft: TaskDraft,
    image: Optional[PreparedImage],
    config: AppConfig,
    user_comment: str = "",
) -> EmailMessage:
    """Собирает UTF-8 письмо с задачей и прикреплённым скриншотом."""
    msg = EmailMessage()
    msg["Subject"] = draft.title
    msg["From"] = config.smtp_username.strip()
    msg["To"] = config.bitrix_task_email.strip()

    body = format_description_for_bitrix(draft, user_comment)
    if draft.deadline_iso:
        body = f"{body}\n\nСрок из скриншота: {draft.deadline_iso}"

    msg.set_content(body, charset="utf-8")

    if image is not None:
        subtype = image.mime_type.split("/", 1)[1] if "/" in image.mime_type else "png"
        msg.add_attachment(
            image.data,
            maintype="image",
            subtype=subtype,
            filename=image.filename,
        )

    return msg


def _open_smtp_client(config: AppConfig, timeout: int = 30) -> smtplib.SMTP:
    host = config.smtp_host.strip()
    port = int(config.smtp_port)
    if config.smtp_use_ssl:
        context = ssl.create_default_context()
        return smtplib.SMTP_SSL(host, port, timeout=timeout, context=context)

    client = smtplib.SMTP(host, port, timeout=timeout)
    client.ehlo()
    client.starttls(context=ssl.create_default_context())
    client.ehlo()
    return client


def _translate_smtp_error(exc: Exception) -> str:
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return (
            "SMTP отклонил логин или пароль. Для Gmail нужен именно «Пароль приложения» "
            "(16 символов), а не обычный пароль от аккаунта."
        )
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "Истекло время ожидания ответа SMTP-сервера. Проверьте порт и соединение."
    if isinstance(exc, (smtplib.SMTPException, OSError)):
        return f"Ошибка отправки письма через SMTP: {exc}"
    return f"Не удалось отправить письмо: {exc}"


def send_task_email(
    draft: TaskDraft,
    image: Optional[PreparedImage],
    config: AppConfig,
    user_comment: str = "",
) -> TaskResult:
    """Отправляет задачу письмом на спец-адрес Битрикс24."""
    from .pipeline import TaskResult

    username = config.smtp_username.strip()
    password = clean_smtp_password(config.smtp_password, config.smtp_host)
    recipient = config.bitrix_task_email.strip()

    if not recipient or not config.smtp_host.strip() or not username or not password:
        raise EmailSendError(
            "Не заполнены настройки почты. Откройте настройки → вкладка «Почта (запасной)»."
        )

    msg = build_task_email(draft, image, config, user_comment)
    warnings: list[str] = []
    if image is not None and len(image.data) > 14 * 1024 * 1024:
        warnings.append(
            "Размер скриншота превышает 14 МБ — Битрикс24 может не прикрепить его из письма."
        )

    try:
        with _open_smtp_client(config) as client:
            client.login(username, password)
            client.send_message(msg)
    except EmailSendError:
        raise
    except Exception as exc:
        raise EmailSendError(_translate_smtp_error(exc)) from exc

    description = format_description_for_bitrix(draft, user_comment)
    return TaskResult(
        title=draft.title,
        description=description,
        mode="email",
        task_id=None,
        task_url=None,
        warnings=warnings,
    )


def test_smtp_connection(config: AppConfig) -> str:
    """Проверяет авторизацию на SMTP-сервере без отправки письма."""
    username = config.smtp_username.strip()
    password = clean_smtp_password(config.smtp_password, config.smtp_host)

    if not config.smtp_host.strip() or not username or not password:
        raise EmailSendError("Заполните SMTP-сервер, логин Gmail и пароль приложения.")

    try:
        with _open_smtp_client(config, timeout=20) as client:
            client.login(username, password)
            client.noop()
    except EmailSendError:
        raise
    except Exception as exc:
        raise EmailSendError(_translate_smtp_error(exc)) from exc

    return f"SMTP OK: подключение к {config.smtp_host}:{config.smtp_port} успешно."
