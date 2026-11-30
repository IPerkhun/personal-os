from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from pypdf import PdfReader, PdfWriter

import personal_ai.documents as documents
from personal_ai.documents import DocumentError, extract_document


def docx(xml: str | bytes, extra_entries: int = 0) -> bytes:
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", xml)
        for number in range(extra_entries):
            archive.writestr(f"unused/{number}", b"")
    return output.getvalue()


def pdf(text: str = "Sample document text") -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    result, offsets = bytearray(b"%PDF-1.4\n"), [0]
    for number, value in enumerate(objects, 1):
        offsets.append(len(result))
        result.extend(f"{number} 0 obj\n".encode() + value + b"\nendobj\n")
    startxref = len(result)
    result.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        result.extend(f"{offset:010d} 00000 n \n".encode())
    result.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{startxref}\n%%EOF\n".encode()
    )
    return bytes(result)


def test_real_text_docx_and_pdf_extraction_and_safe_names():
    text = "Встреча в Казани\nГостиница Волга"
    for encoding in ("utf-8", "utf-8-sig", "utf-16", "cp1251"):
        document = extract_document("../../план\x00.txt", text.encode(encoding))
        assert document.name == "план.txt" and document.text == text and not document.truncated
    xml = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>План поездки</w:t><w:tab/><w:t>Казань</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>Волга</w:t></w:r></w:p></w:body></w:document>"
    )
    document = extract_document("C:\\temp\\план.docx", docx(xml))
    assert document.name == "план.docx" and document.text == "План поездки\tКазань\nВолга"
    document = extract_document("report.pdf", pdf())
    assert "Sample document text" in document.text and not document.truncated
    assert len(extract_document("a" * 300 + ".txt", b"text").name) == 180


def test_invalid_unsupported_encrypted_and_scan_documents_fail_safely():
    for name, data in (("bad.pdf", b"not a PDF"), ("bad.docx", b"broken zip"), ("empty.txt", b"")):
        with pytest.raises(DocumentError):
            extract_document(name, data)
    with pytest.raises(DocumentError, match="Поддерживаются"):
        extract_document("program.exe", b"MZ example")
    with pytest.raises(DocumentError, match="текстовый"):
        extract_document("binary.txt", b"a\x00b")
    output = BytesIO()
    writer = PdfWriter()
    writer.add_page(PdfReader(BytesIO(pdf())).pages[0])
    writer.encrypt("test-password")
    writer.write(output)
    with pytest.raises(DocumentError, match="зашифрован"):
        extract_document("protected.pdf", output.getvalue())
    output = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(output)
    with pytest.raises(DocumentError, match="OCR"):
        extract_document("scan.pdf", output.getvalue())


def test_byte_text_page_and_zip_safety_bounds(monkeypatch):
    with pytest.raises(DocumentError, match="8 МБ"):
        extract_document("large.txt", b"x" * (documents.MAX_FILE_BYTES + 1))
    document = extract_document("long.md", b"x" * (documents.MAX_TEXT_CHARS + 1))
    assert len(document.text) == documents.MAX_TEXT_CHARS and document.truncated
    with pytest.raises(DocumentError, match="распаковки"):
        extract_document("entries.docx", docx("<document/>", documents.MAX_DOCX_ENTRIES))
    declaration = '<?xml version="1.0"?><!DOCTYPE doc [<!ENTITY x "unsafe">]><doc>&x;</doc>'
    for encoding in ("utf-8", "utf-16"):
        with pytest.raises(DocumentError, match="XML-объявления"):
            extract_document("entity.docx", docx(declaration.encode(encoding)))
    monkeypatch.setattr(documents, "MAX_DOCX_XML_BYTES", 30)
    with pytest.raises(DocumentError, match="часть DOCX"):
        extract_document("large-xml.docx", docx("<document>" + "x" * 1000 + "</document>"))
    monkeypatch.setattr(documents, "MAX_DOCX_UNPACKED_BYTES", 30)
    with pytest.raises(DocumentError, match="распаковки"):
        extract_document("expanded.docx", docx("<document>" + "x" * 100 + "</document>"))
    monkeypatch.setattr(documents, "MAX_PDF_PAGES", 1)
    writer = PdfWriter()
    page = PdfReader(BytesIO(pdf())).pages[0]
    writer.add_page(page)
    writer.add_page(page)
    output = BytesIO()
    writer.write(output)
    document = extract_document("two-pages.pdf", output.getvalue())
    assert document.truncated and document.text.count("Sample document text") == 1
