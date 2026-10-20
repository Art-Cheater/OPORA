"""Проверка файлов для печати и преобразование в PDF.

Без обращения к БД: модуль вызывается из print-worker (отдельный контейнер)
или, для локальной разработки, прямо из запроса (PRINT_CONVERT_INLINE=1).

- PDF проверяется и печатается как есть;
- JPG/PNG вписываются в лист A4 (PyMuPDF);
- TXT вёрстается в PDF (PyMuPDF, шрифты с кириллицей встроены в MuPDF);
- DOCX/XLSX/PPTX — LibreOffice headless с лимитом времени и памяти.
"""

from __future__ import annotations

import html
import os
import shutil
import signal
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

KIND_PDF = "pdf"
KIND_IMAGE = "image"
KIND_TEXT = "text"
KIND_OFFICE = "office"

# расширение -> (тип, MIME)
SUPPORTED: dict[str, tuple[str, str]] = {
    ".pdf": (KIND_PDF, "application/pdf"),
    ".jpg": (KIND_IMAGE, "image/jpeg"),
    ".jpeg": (KIND_IMAGE, "image/jpeg"),
    ".png": (KIND_IMAGE, "image/png"),
    ".txt": (KIND_TEXT, "text/plain"),
    ".docx": (KIND_OFFICE, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ".xlsx": (KIND_OFFICE, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ".pptx": (KIND_OFFICE, "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
}
_OOXML_MAIN_PART = {".docx": "word/document.xml", ".xlsx": "xl/workbook.xml", ".pptx": "ppt/presentation.xml"}
_ZIP_MAX_ENTRIES = 5000
_ZIP_MAX_UNCOMPRESSED = 300 * 1024 * 1024
_ZIP_MAX_RATIO = 200
_TEXT_MAX_BYTES = 5 * 1024 * 1024
_IMAGE_MAX_PIXELS = 80_000_000


class ConversionError(Exception):
    """Понятная пользователю причина, по которой файл нельзя напечатать."""


@dataclass(frozen=True)
class Detected:
    kind: str
    mime: str
    extension: str


def supported_extensions() -> list[str]:
    return sorted(SUPPORTED)


def detect(path: Path, original_name: str) -> Detected:
    """Тип файла по расширению и фактическому содержимому (сигнатуре)."""
    ext = Path(original_name).suffix.lower()
    if ext not in SUPPORTED:
        raise ConversionError(
            f"Формат «{ext or 'без расширения'}» не поддерживается. "
            f"Можно: {', '.join(e.lstrip('.').upper() for e in supported_extensions())}."
        )
    kind, mime = SUPPORTED[ext]
    size = path.stat().st_size
    if size <= 0:
        raise ConversionError("Файл пустой.")
    with path.open("rb") as handle:
        head = handle.read(16)
    if kind == KIND_PDF and not head.startswith(b"%PDF"):
        raise ConversionError("Файл назван .pdf, но не является PDF-документом.")
    if kind == KIND_IMAGE:
        if mime == "image/jpeg" and not head.startswith(b"\xff\xd8\xff"):
            raise ConversionError("Файл назван как JPEG, но содержимое другое.")
        if mime == "image/png" and not head.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ConversionError("Файл назван как PNG, но содержимое другое.")
    if kind == KIND_OFFICE:
        _check_ooxml(path, ext)
    if kind == KIND_TEXT:
        if size > _TEXT_MAX_BYTES:
            raise ConversionError("Текстовый файл больше 5 МБ — сохраните его в PDF.")
        _read_text(path)
    return Detected(kind=kind, mime=mime, extension=ext)


def _check_ooxml(path: Path, ext: str) -> None:
    if not zipfile.is_zipfile(path):
        raise ConversionError(f"Файл назван {ext}, но это не документ Office.")
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if len(infos) > _ZIP_MAX_ENTRIES:
                raise ConversionError("Документ слишком сложный (слишком много частей).")
            total = sum(info.file_size for info in infos)
            packed = max(1, sum(info.compress_size for info in infos))
            if total > _ZIP_MAX_UNCOMPRESSED or total / packed > _ZIP_MAX_RATIO:
                raise ConversionError("Документ слишком большой после распаковки.")
            names = {info.filename for info in infos}
    except zipfile.BadZipFile as exc:
        raise ConversionError("Документ повреждён.") from exc
    if "[Content_Types].xml" not in names or _OOXML_MAIN_PART[ext] not in names:
        raise ConversionError(f"Файл назван {ext}, но внутри другой тип документа.")


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    if b"\x00" in raw:
        raise ConversionError("Файл .txt содержит двоичные данные — это не текст.")
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ConversionError("Не удалось прочитать текст: кодировка не UTF-8 и не Windows-1251.")


def _fitz():
    import pymupdf

    return pymupdf


def inspect_pdf(path: Path, max_pages: int) -> int:
    """Проверяет PDF и возвращает число страниц."""
    fitz = _fitz()
    try:
        doc = fitz.open(path)
    except Exception as exc:  # noqa: BLE001 — сообщение пользователю без деталей
        raise ConversionError("PDF повреждён или не читается.") from exc
    try:
        if doc.needs_pass:
            raise ConversionError("PDF защищён паролем — снимите защиту и загрузите снова.")
        pages = doc.page_count
    finally:
        doc.close()
    if pages <= 0:
        raise ConversionError("В PDF нет страниц.")
    if pages > max_pages:
        raise ConversionError(f"В документе {pages} стр. — больше лимита {max_pages}.")
    return pages


def to_pdf(src: Path, detected: Detected, out_path: Path, *, soffice_bin: str, timeout: int) -> None:
    """Пишет PDF в out_path. Для PDF-источника вызывающий берёт исходник как есть."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if detected.kind == KIND_IMAGE:
        _image_to_pdf(src, out_path)
    elif detected.kind == KIND_TEXT:
        _text_to_pdf(_read_text(src), out_path)
    elif detected.kind == KIND_OFFICE:
        _office_to_pdf(src, detected.extension, out_path, soffice_bin=soffice_bin, timeout=timeout)
    else:
        raise ConversionError("Этот файл не требует преобразования.")
    if not out_path.exists() or out_path.stat().st_size == 0:
        raise ConversionError("Преобразование не дало результата.")


def _image_to_pdf(src: Path, out_path: Path) -> None:
    fitz = _fitz()
    try:
        pix = fitz.Pixmap(str(src))
    except Exception as exc:  # noqa: BLE001
        raise ConversionError("Изображение повреждено или не читается.") from exc
    if pix.width * pix.height > _IMAGE_MAX_PIXELS:
        raise ConversionError("Изображение слишком большое для печати.")
    width, height = pix.width, pix.height
    pix = None
    a4 = fitz.paper_rect("a4")
    page_rect = a4 if height >= width else fitz.Rect(0, 0, a4.height, a4.width)
    doc = fitz.open()
    try:
        page = doc.new_page(width=page_rect.width, height=page_rect.height)
        margin = 28  # ~1 см
        page.insert_image(page_rect + (margin, margin, -margin, -margin), filename=str(src), keep_proportion=True)
        doc.save(out_path, deflate=True)
    finally:
        doc.close()


def _text_to_pdf(text: str, out_path: Path) -> None:
    body = html.escape(text.replace("\r\n", "\n").replace("\r", "\n"))
    story_html = (
        "<pre style=\"font-family: monospace; font-size: 10pt; white-space: pre-wrap;\">"
        f"{body}</pre>"
    )
    write_story_pdf(story_html, out_path)


def write_story_pdf(story_html: str, out_path: Path) -> None:
    fitz = _fitz()
    story = fitz.Story(html=story_html)
    mediabox = fitz.paper_rect("a4")
    where = mediabox + (50, 50, -50, -50)
    writer = fitz.DocumentWriter(str(out_path))
    try:
        more = 1
        pages = 0
        while more:
            device = writer.begin_page(mediabox)
            more, _ = story.place(where)
            story.draw(device)
            writer.end_page()
            pages += 1
            if pages > 2000:
                raise ConversionError("Текст слишком длинный.")
    finally:
        writer.close()


def _limit_resources() -> None:  # pragma: no cover — выполняется в дочернем процессе
    import resource

    os.setsid()
    limits = (
        (resource.RLIMIT_AS, 3 * 1024**3),  # память
        (resource.RLIMIT_FSIZE, 512 * 1024**2),  # размер записываемых файлов
        (resource.RLIMIT_CPU, 300),  # процессорное время, с
    )
    for name, value in limits:
        try:
            resource.setrlimit(name, (value, value))
        except (ValueError, OSError):  # macOS не поддерживает часть лимитов
            pass


def soffice_available(soffice_bin: str) -> bool:
    return shutil.which(soffice_bin) is not None


def _office_to_pdf(src: Path, ext: str, out_path: Path, *, soffice_bin: str, timeout: int) -> None:
    binary = shutil.which(soffice_bin)
    if not binary:
        raise ConversionError(
            "Преобразование документов Office временно недоступно на сервере. Сохраните файл в PDF и загрузите его."
        )
    with tempfile.TemporaryDirectory(prefix="opora-print-") as work:
        work_dir = Path(work)
        # Отдельный профиль LibreOffice на каждое преобразование: нет общего состояния и блокировок.
        source = work_dir / f"source{ext}"
        shutil.copyfile(src, source)
        profile = (work_dir / "profile").as_uri()
        cmd = [
            binary,
            f"-env:UserInstallation={profile}",
            "--headless",
            "--norestore",
            "--nologo",
            "--nodefault",
            "--nolockcheck",
            "--convert-to",
            "pdf",
            "--outdir",
            str(work_dir / "out"),
            str(source),
        ]
        env = {
            "HOME": str(work_dir),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "LANG": "ru_RU.UTF-8",
            "SAL_USE_VCLPLUGIN": "svp",
        }
        preexec = _limit_resources if os.name == "posix" else None
        process = subprocess.Popen(  # noqa: S603 — фиксированный список аргументов, без shell
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            cwd=work_dir,
            preexec_fn=preexec,
        )
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            _kill_group(process)
            raise ConversionError(f"Преобразование заняло больше {timeout} с и остановлено.") from exc
        result = work_dir / "out" / "source.pdf"
        if process.returncode != 0 or not result.exists():
            raise ConversionError("Не удалось преобразовать документ в PDF. Проверьте, что он открывается в Office.")
        shutil.move(str(result), out_path)


def _kill_group(process: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:  # pragma: no cover
            process.kill()
    except (ProcessLookupError, PermissionError):
        pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:  # pragma: no cover
        pass
