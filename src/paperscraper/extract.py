"""Turn a downloaded PDF or Word file into page-level text."""

from __future__ import annotations

import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

OCR_MIN_CHARS = 40  # a page with less text than this probably has no text layer


@dataclass
class Extracted:
    pages: list[str]
    sections: dict[int, str] = field(default_factory=dict)  # page number -> heading that starts there
    ocr_pages: int = 0  # pages with no usable text, after text recognition has been tried

    def section_for(self, page_no: int) -> str | None:
        starts = [p for p in self.sections if p <= page_no]
        return self.sections[max(starts)] if starts else None


def _tidy(text: str) -> str:
    text = text.replace("\x00", "").replace("­", "")
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def extract_pdf(path: Path) -> Extracted:
    import pymupdf as fitz

    from . import ocr

    use_ocr = ocr.available()
    with fitz.open(path) as doc:
        pages = []
        for page in doc:
            text = _tidy(page.get_text("text"))
            if len(text) < OCR_MIN_CHARS and use_ocr:  # a scanned page: read it from its image
                try:
                    text = _tidy(ocr.read_page(page)) or text
                except Exception:  # noqa: S110 - an unreadable image leaves the page as it was
                    pass
            pages.append(text)
        sections: dict[int, str] = {}
        try:
            for level, title, page_no in doc.get_toc():
                title = re.sub(r"\s+", " ", title).strip()
                if level <= 2 and title and 1 <= page_no <= len(pages):
                    sections.setdefault(page_no, title[:300])
        except Exception:  # damaged outline: carry on without headings
            sections = {}
    ocr = sum(1 for p in pages if len(p) < OCR_MIN_CHARS)
    return Extracted(pages, sections, ocr)


def extract_docx(path: Path, page_chars: int = 3500) -> Extracted:
    """Word files have no fixed pages, so text is cut into page-sized blocks at paragraph breaks."""
    import docx

    d = docx.Document(str(path))
    paras = [p.text.strip() for p in d.paragraphs if p.text.strip()]
    for table in d.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                paras.append(" | ".join(dict.fromkeys(cells)))
    pages, cur, size = [], [], 0
    for p in paras:
        if size + len(p) > page_chars and cur:
            pages.append("\n\n".join(cur))
            cur, size = [], 0
        cur.append(p)
        size += len(p)
    if cur:
        pages.append("\n\n".join(cur))
    return Extracted(pages or [""])


def extract_zip(path: Path, max_member_bytes: int = 300 * 1024 * 1024) -> Extracted:
    """A zip of papers (some trusts publish one per meeting): read each PDF or Word file in name order.

    Members are read into temporary files with fixed names; nothing is unpacked to the paths in the archive.
    """
    out = Extracted(pages=[])
    with zipfile.ZipFile(path) as zf, tempfile.TemporaryDirectory() as tmp:
        members = sorted((m for m in zf.infolist() if not m.is_dir()), key=lambda m: m.filename.lower())
        for m in members:
            name = m.filename.rsplit("/", 1)[-1]
            ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
            if ext not in ("pdf", "docx") or name.startswith(("~", ".")) or m.file_size > max_member_bytes:
                continue
            target = Path(tmp) / f"member.{ext}"
            with zf.open(m) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            try:
                part = extract_pdf(target) if ext == "pdf" else extract_docx(target)
            except Exception:  # noqa: S112 - one unreadable member should not lose the rest of the pack
                continue
            offset = len(out.pages)
            out.sections[offset + 1] = name.rsplit(".", 1)[0]
            for page_no, heading in part.sections.items():
                if page_no > 1:
                    out.sections[offset + page_no] = heading
            out.pages.extend(part.pages)
            out.ocr_pages += part.ocr_pages
    if not out.pages:
        raise ValueError("zip contains no readable PDF or Word files")
    return out


def _is_word(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as zf:
            return "word/document.xml" in zf.namelist()
    except zipfile.BadZipFile:
        return False


def extract(path: Path, ext: str) -> Extracted:
    if ext == "pdf":
        return extract_pdf(path)
    if ext == "zip" or (ext == "docx" and zipfile.is_zipfile(path) and not _is_word(path)):
        return extract_zip(path)
    if ext == "docx":
        return extract_docx(path)
    raise ValueError(f"unsupported file type: {ext}")
