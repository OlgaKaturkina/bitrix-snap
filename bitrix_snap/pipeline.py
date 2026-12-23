"""Оркестратор пайплайна: параллельный AI-анализ и загрузка на Диск Битрикс24 с замерами времени."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Literal, Optional

import requests

from .ai_analyzer import analyze_screenshot
from .bitrix_webhook import BitrixError, BitrixWebhookClient
from .config import AppConfig, validate_ready_for_send
from .email_sender import send_task_email
from .image_utils import PreparedImage


@dataclass(frozen=True)
class StageTimings:
    """Время выполнения этапов создания задачи (в секундах)."""

    total_sec: float
    ai_sec: float
    disk_sec: Optional[float] = None
    task_sec: Optional[float] = None
    email_sec: Optional[float] = None
    parallel_disk: bool = False

    def format_short(self) -> str:
        """Форматирует компактную строку с общим временем и разбивкой по этапам."""
        parts = [f"AI {self.ai_sec:.1f} с"]
        if self.disk_sec is not None:
            suffix = " пар." if self.parallel_disk else ""
            parts.append(f"Диск {self.disk_sec:.1f} с{suffix}")
        if self.task_sec is not None:
            parts.append(f"Задача {self.task_sec:.1f} с")
        if self.email_sec is not None:
            parts.append(f"Почта {self.email_sec:.1f} с")
        return f"{self.total_sec:.1f} с ({' • '.join(parts)})"


@dataclass
class TaskResult:
    """Результат отправки задачи в Битрикс24."""

    title: str
    description: str
    mode: Literal["webhook", "email"]
    task_id: Optional[str] = None
    task_url: Optional[str] = None
    warnings: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=lambda: datetime.now().strftime("%H:%M"))
    timings: Optional[StageTimings] = None


def process_screenshot_to_task(
    image: PreparedImage,
    config: AppConfig,
    user_comment: str = "",
    on_progress: Optional[Callable[[str], None]] = None,
) -> TaskResult:
    """Выполняет полный цикл создания задачи из скриншота с параллельной загрузкой на Диск."""
    missing = validate_ready_for_send(config)
    if missing:
        raise ValueError("\n".join(missing))

    t_total = time.perf_counter()

    if config.delivery_mode == "webhook":
        client = BitrixWebhookClient(config.bitrix_webhook_url)

        if config.attach_screenshot:
            if on_progress:
                on_progress("Анализирую скриншот и загружаю его на Диск Битрикс24...")

            def _run_ai():
                t0 = time.perf_counter()
                draft_res = analyze_screenshot(
                    image=image,
                    config=config,
                    user_comment=user_comment,
                )
                return draft_res, time.perf_counter() - t0

            def _run_disk():
                t0 = time.perf_counter()
                try:
                    file_id = client.upload_screenshot(
                        image=image,
                        user_id=client.info.user_id,
                        folder_name=config.disk_folder_name,
                    )
                    return file_id, None, time.perf_counter() - t0
                except (BitrixError, requests.RequestException) as exc:
                    warn = (
                        f"Скриншот не удалось прикрепить (задача создана без вложения): {exc}"
                    )
                    return None, warn, time.perf_counter() - t0

            executor = ThreadPoolExecutor(max_workers=2)
            ai_failed = False
            try:
                ai_future = executor.submit(_run_ai)
                disk_future = executor.submit(_run_disk)
                try:
                    draft, ai_sec = ai_future.result()
                except Exception:
                    ai_failed = True
                    executor.shutdown(wait=False, cancel_futures=True)
                    raise
                disk_file_id, upload_warning, disk_sec = disk_future.result()
            finally:
                if not ai_failed:
                    executor.shutdown(wait=True)

            if on_progress:
                on_progress("Создаю задачу в Битрикс24...")

            t_task = time.perf_counter()
            result = client.create_task(
                draft=draft,
                image=image,
                config=config,
                user_comment=user_comment,
                preuploaded_disk_file_id=disk_file_id,
                skip_upload=True,
                extra_warnings=[upload_warning] if upload_warning else None,
            )
            task_sec = time.perf_counter() - t_task
            result.timings = StageTimings(
                total_sec=time.perf_counter() - t_total,
                ai_sec=ai_sec,
                disk_sec=disk_sec,
                task_sec=task_sec,
                parallel_disk=True,
            )
            return result

        if on_progress:
            on_progress("Анализирую скриншот...")
        t_ai = time.perf_counter()
        draft = analyze_screenshot(image=image, config=config, user_comment=user_comment)
        ai_sec = time.perf_counter() - t_ai

        if on_progress:
            on_progress("Создаю задачу в Битрикс24...")
        t_task = time.perf_counter()
        result = client.create_task(
            draft=draft,
            image=image,
            config=config,
            user_comment=user_comment,
        )
        task_sec = time.perf_counter() - t_task
        result.timings = StageTimings(
            total_sec=time.perf_counter() - t_total,
            ai_sec=ai_sec,
            task_sec=task_sec,
            parallel_disk=False,
        )
        return result

    if on_progress:
        on_progress("Анализирую скриншот...")
    t_ai = time.perf_counter()
    draft = analyze_screenshot(image=image, config=config, user_comment=user_comment)
    ai_sec = time.perf_counter() - t_ai

    if on_progress:
        on_progress("Отправляю задачу письмом на адрес Битрикс24...")
    t_email = time.perf_counter()
    result = send_task_email(
        draft=draft,
        image=image,
        config=config,
        user_comment=user_comment,
    )
    email_sec = time.perf_counter() - t_email
    result.timings = StageTimings(
        total_sec=time.perf_counter() - t_total,
        ai_sec=ai_sec,
        email_sec=email_sec,
    )
    return result
