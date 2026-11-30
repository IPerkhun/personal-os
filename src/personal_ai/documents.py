"""Bounded text extraction from in-memory uploads; no OCR or file execution."""

from __future__ import annotations

import codecs
import unicodedata
from dataclasses import dataclass
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_TEXT_CHARS = 120000
SUPPORTED_SUFFIXES = {".pdf", ".docx", ".txt", ".md", ".csv", ".tsv", ".json", ".log"}
MAX_PDF_PAGES = 80
MAX_DOCX_ENTRIES = 256
MAX_DOCX_UNPACKED_BYTES = 32 * 1024 * 1024
MAX_DOCX_XML_BYTES = 4 * 1024 * 1024
_WORD_NAMESPACES = {
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "http://purl.oclc.org/ooxml/wordprocessingml/main",
}


class DocumentError(RuntimeError):
    """An upload could not be read; messages contain no document data."""


@dataclass(frozen=True)
class ExtractedDocument:
    name: str
    text: str
    truncated: bool = False


def _safe_name(filename: str) -> tuple[str, str]:
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(char for char in name if not unicodedata.category(char).startswith("C"))
    name = name.strip().strip(".") or "документ"
    suffix = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if len(name) > 180:
        name = name[: 180 - len(suffix)] + suffix if len(suffix) <= 10 else name[:180]
    return name, suffix


def _finish(name: str, text: str, truncated: bool = False) -> ExtractedDocument:
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise DocumentError("В документе нет читаемого текста.")
    return ExtractedDocument(name, text[:MAX_TEXT_CHARS], truncated or len(text) > MAX_TEXT_CHARS)


def _decode_text(data: bytes) -> str:
    try:
        if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            text = data.decode("utf-16")
        else:
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = data.decode("cp1251")
    except UnicodeError:
        raise DocumentError(
            "Не удалось прочитать кодировку текста. Сохраните файл в UTF-8."
        ) from None
    controls = sum(ord(char) < 32 and char not in "\r\n\t" for char in text)
    if "\x00" in text or controls > max(4, len(text) // 100):
        raise DocumentError("Файл не похож на текстовый. Сохраните его как UTF-8 или PDF/DOCX.")
    return text


def _docx_text(data: bytes) -> tuple[str, bool]:
    try:
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            if (
                len(entries) > MAX_DOCX_ENTRIES
                or sum(entry.file_size for entry in entries) > MAX_DOCX_UNPACKED_BYTES
            ):
                raise DocumentError("DOCX слишком большой или сложный после распаковки.")
            document = archive.getinfo("word/document.xml")
            if document.flag_bits & 1:
                raise DocumentError("Зашифрованные DOCX пока не поддерживаются.")
            if document.file_size > MAX_DOCX_XML_BYTES:
                raise DocumentError("Текстовая часть DOCX слишком велика.")
            with archive.open(document) as stream:
                xml = stream.read(MAX_DOCX_XML_BYTES + 1)
            if len(xml) > MAX_DOCX_XML_BYTES:
                raise DocumentError("Текстовая часть DOCX слишком велика.")
        # Removing zero padding catches UTF-16/32 declarations as well as UTF-8.
        declarations = xml.replace(b"\x00", b"").upper()
        if b"<!DOCTYPE" in declarations or b"<!ENTITY" in declarations:
            raise DocumentError("DOCX содержит неподдерживаемые XML-объявления.")
        parts, length, truncated = [], 0, False
        for nodes, (_, element) in enumerate(
            ElementTree.iterparse(BytesIO(xml), events=("end",)), start=1
        ):
            if nodes > 100000:
                raise DocumentError("DOCX слишком сложный для обработки.")
            namespace, _, tag = element.tag.rpartition("}")
            piece = ""
            if namespace.lstrip("{") in _WORD_NAMESPACES:
                if tag == "t":
                    piece = element.text or ""
                elif tag == "tab":
                    piece = "\t"
                elif tag in {"p", "br", "cr"}:
                    piece = "\n"
            if piece:
                remaining = max(0, MAX_TEXT_CHARS - length)
                parts.append(piece[:remaining])
                length += min(remaining, len(piece))
                truncated |= len(piece) > remaining
            element.clear()
        return "".join(parts), truncated
    except DocumentError:
        raise
    except Exception:
        raise DocumentError(
            "Не удалось прочитать DOCX: файл повреждён или имеет другой формат."
        ) from None


def _pdf_text(data: bytes) -> tuple[str, bool]:
    try:
        from pypdf import PdfReader, apply_configuration

        # Context-local limits also apply inside the worker thread used by the caller.
        with apply_configuration(
            maximum_declared_stream_length=MAX_FILE_BYTES,
            zlib_maximum_output_length=MAX_FILE_BYTES,
            lzw_maximum_output_length=MAX_FILE_BYTES,
            run_length_maximum_output_length=MAX_FILE_BYTES,
            brotli_maximum_output_length=MAX_FILE_BYTES,
            array_based_stream_maximum_output_length=MAX_FILE_BYTES,
            stream_decoding_work_maximum_length=4 * MAX_FILE_BYTES,
            stream_parsing_work_maximum_count=200000,
            page_tree_maximum_entries=10000,
            xform_maximum_invocations_per_extraction=1000,
            jbig2dec_binary=None,
        ):
            reader = PdfReader(BytesIO(data), strict=True)
            if reader.is_encrypted:
                raise DocumentError("PDF зашифрован. Пришлите копию без пароля.")
            page_count = len(reader.pages)
            parts, length = [], 0
            truncated = page_count > MAX_PDF_PAGES
            for index in range(min(page_count, MAX_PDF_PAGES)):
                text = reader.pages[index].extract_text() or ""
                if not text:
                    continue
                piece = text + "\n"
                remaining = MAX_TEXT_CHARS - length
                parts.append(piece[:remaining])
                length += min(remaining, len(piece))
                if len(piece) > remaining or length == MAX_TEXT_CHARS:
                    truncated |= len(piece) > remaining or index + 1 < page_count
                    break
            result = "".join(parts)
            if not result.strip():
                raise DocumentError(
                    "В PDF нет извлекаемого текста. Возможно, это скан; OCR пока не поддерживается."
                )
            return result, truncated
    except DocumentError:
        raise
    except Exception:
        raise DocumentError(
            "Не удалось прочитать PDF: файл повреждён или слишком сложный."
        ) from None


def extract_document(filename: str, data: bytes) -> ExtractedDocument:
    if len(data) > MAX_FILE_BYTES:
        raise DocumentError("Файл больше 8 МБ. Пришлите документ меньшего размера.")
    name, suffix = _safe_name(filename)
    if suffix not in SUPPORTED_SUFFIXES:
        raise DocumentError("Поддерживаются PDF, DOCX, TXT, MD, CSV, TSV, JSON и LOG без OCR.")
    if not data:
        raise DocumentError("Файл пустой. Пришлите документ с текстом.")
    if suffix == ".pdf":
        text, truncated = _pdf_text(data)
    elif suffix == ".docx":
        text, truncated = _docx_text(data)
    else:
        text, truncated = _decode_text(data), False
    return _finish(name, text, truncated)
