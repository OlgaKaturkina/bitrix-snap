"""Подготовка скриншотов: поворот EXIF, быстрое сжатие, pass-through PNG и безопасное имя файла."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from PIL import Image, ImageOps, UnidentifiedImageError

UNSAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


@dataclass(frozen=True)
class PreparedImage:
    """Подготовленное к отправке в Gemini и Битрикс24 изображение."""

    data: bytes
    mime_type: str
    filename: str
    width: int
    height: int


def sanitize_filename(name: str, fallback_ext: str = ".png") -> str:
    """Удаляет запрещённые символы и ограничивает длину имени файла до 120 символов."""
    ext = fallback_ext if fallback_ext.startswith(".") else f".{fallback_ext}"
    ext = ext.lower()

    cleaned = UNSAFE_FILENAME_RE.sub("_", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")

    if not cleaned:
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        return f"screenshot_{stamp}{ext}"

    p = Path(cleaned)
    stem = p.stem.strip(" .") or f"screenshot_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}"
    suffix = p.suffix.lower()
    if suffix and not UNSAFE_FILENAME_RE.search(suffix) and len(suffix) <= 10:
        ext = suffix

    max_stem_len = max(1, 120 - len(ext))
    if len(stem) > max_stem_len:
        stem = stem[:max_stem_len].rstrip(" .")

    return f"{stem}{ext}"


def _encode_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=3)
    return buf.getvalue()


def _flatten_to_rgb(img: Image.Image) -> Image.Image:
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[-1])
        return background
    return img.convert("RGB")


def _encode_jpeg(img: Image.Image, quality: int) -> bytes:
    buf = io.BytesIO()
    rgb = _flatten_to_rgb(img)
    rgb.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def _replace_extension(filename: str, new_ext: str) -> str:
    p = Path(filename)
    return sanitize_filename(f"{p.stem}{new_ext}", fallback_ext=new_ext)


def prepare_pil_image(
    img: Image.Image,
    source_name: Optional[str] = None,
    max_side: int = 2048,
    max_bytes: int = 12 * 1024 * 1024,
) -> PreparedImage:
    """Масштабирует PIL-изображение при необходимости и быстро кодирует в PNG или JPEG."""
    width, height = img.size
    if max(width, height) > max_side:
        scale = max_side / float(max(width, height))
        new_size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
        img = img.resize(new_size, Image.Resampling.LANCZOS)
        width, height = img.size

    if img.mode not in ("RGB", "RGBA", "L", "LA", "P"):
        img = img.convert("RGBA" if "A" in img.getbands() else "RGB")

    png_bytes = _encode_png(img)
    base_name = sanitize_filename(source_name or "", fallback_ext=".png")

    if len(png_bytes) <= max_bytes:
        return PreparedImage(
            data=png_bytes,
            mime_type="image/png",
            filename=_replace_extension(base_name, ".png"),
            width=width,
            height=height,
        )

    best_jpeg = b""
    for quality in (88, 78, 68, 55):
        candidate = _encode_jpeg(img, quality)
        best_jpeg = candidate
        if len(candidate) <= max_bytes:
            break

    return PreparedImage(
        data=best_jpeg,
        mime_type="image/jpeg",
        filename=_replace_extension(base_name, ".jpg"),
        width=width,
        height=height,
    )


def prepare_raw_rgb_image(
    raw_bytes: bytes,
    width: int,
    height: int,
    stride: int,
    source_name: Optional[str] = None,
    max_side: int = 2048,
    max_bytes: int = 12 * 1024 * 1024,
) -> PreparedImage:
    """Готовит изображение напрямую из буфера RGB888 (с учётом выравнивания stride) без лишнего PNG."""
    if not raw_bytes or width <= 0 or height <= 0:
        raise ValueError("Пустой буфер изображения.")
    if stride < width * 3 or len(raw_bytes) < stride * height:
        raise ValueError("Некорректные размеры буфера RGB888.")
    img = Image.frombuffer("RGB", (width, height), raw_bytes, "raw", "RGB", stride, 1).copy()
    return prepare_pil_image(img, source_name=source_name, max_side=max_side, max_bytes=max_bytes)


def prepare_image_bytes(
    raw_bytes: bytes,
    source_name: Optional[str] = None,
    max_side: int = 2048,
    max_bytes: int = 12 * 1024 * 1024,
) -> PreparedImage:
    """Открывает изображение, избегает перекодирования подходящих PNG и масштабирует при необходимости."""
    if not raw_bytes:
        raise ValueError("Пустой файл изображения.")

    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            orientation = opened.getexif().get(274)
            width, height = opened.size
            if (
                opened.format == "PNG"
                and orientation in (None, 1)
                and max(width, height) <= max_side
                and len(raw_bytes) <= max_bytes
            ):
                base_name = sanitize_filename(source_name or "", fallback_ext=".png")
                return PreparedImage(
                    data=raw_bytes,
                    mime_type="image/png",
                    filename=_replace_extension(base_name, ".png"),
                    width=width,
                    height=height,
                )
            img = ImageOps.exif_transpose(opened)
            img.load()
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError(f"Не удалось прочитать изображение: {exc}") from exc

    return prepare_pil_image(img, source_name=source_name, max_side=max_side, max_bytes=max_bytes)


def load_image_file(path: Path) -> PreparedImage:
    """Загружает и подготавливает изображение с диска."""
    file_path = Path(path)
    if not file_path.is_file():
        raise ValueError(f"Файл не найден: {file_path}")
    return prepare_image_bytes(file_path.read_bytes(), source_name=file_path.name)
