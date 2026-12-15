"""
Turning files into numbered lines of text.

Plain text files are decoded. PDF, Word, PowerPoint and Excel files are converted
to text with their pages, slides or sheets marked, and kept in memory so that the
next search or read of an unchanged file is quick.
"""

import contextlib
import io
import re
import sys
import time
import unicodedata
import warnings
import zipfile
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from datetime import time as clock
from pathlib import Path

from .paths import FileToolError, open_regular_file

TEXT_MAX_BYTES = 20_000_000
DOCUMENT_MAX_BYTES = 50_000_000
DOCUMENT_MAX_CHARS = 20_000_000  # text taken from one document
UNZIPPED_MAX_BYTES = 300_000_000  # Office files are zip archives
UNZIPPED_XML_MAX_BYTES = 150_000_000
CACHE_MAX_BYTES = 200_000_000
LINE_MAX_CHARS = 1000  # longer lines are split, so that all of their text can be read
BINARY_CHECK_BYTES = 8192

# PDFium joins a word split over two lines and leaves this mark where the hyphen was.
# It is kept so that a search can look past it, and shown as a normal hyphen.
LINE_HYPHEN = "\x02"


class Unreadable(FileToolError):
    """The file exists and is allowed, but has no text that can be shown."""


@dataclass(frozen=True, slots=True)
class Section:
    """A page, slide or sheet. `start` is the index of its first line."""

    label: str
    start: int
    empty: bool = False


@dataclass(slots=True)
class Content:
    lines: list[str]
    size: int
    unit: str = ""  # "page", "slide", "sheet", or empty when the file has no sections
    sections: list[Section] = field(default_factory=list)
    cut: str = ""  # why some text is missing, or empty
    wraps: bool = False  # True when a sentence can continue on the next line (PDF)
    continued: set[int] = field(default_factory=set)  # lines that are the rest of the line before
    note: str = ""  # something the reader should know about the text

    def shown(self, index: int) -> str:
        line = self.lines[index]
        return line.replace(LINE_HYPHEN, "-") if self.wraps else line

    def section_at(self, index: int) -> Section | None:
        found = None
        for section in self.sections:
            if section.start > index:
                break
            found = section
        return found

    @property
    def is_blank(self) -> bool:
        return not any(line.strip() for line in self.lines)


class _Builder:
    """Collects sections until the time or size limit is reached."""

    def __init__(self, deadline: float):
        self.deadline = deadline
        self.chars = 0
        self.lines: list[str] = []
        self.sections: list[Section] = []
        self.continued: set[int] = set()
        self.cut = ""
        self.note = ""

    def check(self) -> bool:
        """False once no more text should be added."""
        if not self.cut:
            if self.chars > DOCUMENT_MAX_CHARS:
                self.cut = "the document is too long"
            elif time.monotonic() > self.deadline:
                self.cut = "the time limit was reached (the user can raise it with --time-limit)"
        return not self.cut

    def add(self, text: str) -> None:
        text = clean_text(text)
        self.chars += len(text) + 1
        add_lines(self.lines, self.continued, (line.rstrip() for line in text.split("\n")))

    def start(self, label: str) -> int:
        self.sections.append(Section(label, len(self.lines)))
        return len(self.lines)

    def end(self, start: int) -> None:
        """Closes a section, keeping one blank line when it has no text."""
        while len(self.lines) > start and not self.lines[-1]:
            self.lines.pop()
        if len(self.lines) == start:
            self.lines.append("")
            self.sections[-1] = Section(self.sections[-1].label, start, empty=True)


def add_lines(lines: list[str], continued: set[int], new: Iterable[str]) -> None:
    """Adds lines, splitting long ones after a space where possible. No character is lost."""
    for line in new:
        while len(line) > LINE_MAX_CHARS:
            at = line.rfind(" ", LINE_MAX_CHARS // 2, LINE_MAX_CHARS) + 1 or LINE_MAX_CHARS
            lines.append(line[:at])
            continued.add(len(lines))
            line = line[at:]
        lines.append(line)


def clean_text(text: str) -> str:
    """One kind of line ending, one encoding of accents, no control characters."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\v", "\n").replace("\f", "\n").replace("\x00", "")
    return unicodedata.normalize("NFC", text)


# ---- Plain text ---------------------------------------------------------------------------


def decode_text(data: bytes) -> str | None:
    """The text of a file, or None when it is binary."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16", errors="replace")
    elif b"\x00" in data[:BINARY_CHECK_BYTES]:
        return None
    else:
        text = data.decode("utf-8-sig", errors="replace")
        bad = text.count("\N{REPLACEMENT CHARACTER}")
        if bad and not data.startswith(b"\xef\xbb\xbf") and bad >= sum(1 for c in text if c > "\x7f") - bad:
            text = data.decode("cp1252", errors="replace")  # older Windows and Latin-1 text
    return unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))


def _read_text(data: bytes) -> Content:
    text = decode_text(data)
    if text is None:
        raise Unreadable("it is a binary file, so it has no text to show")
    content = Content([], len(data))
    if text:
        add_lines(content.lines, content.continued, text.removesuffix("\n").split("\n"))
    return content


# ---- PDF ------------------------------------------------------------------------------------


_DOT_LEADER = re.compile(r"(?:[ \t]*\.){6,}[ \t]*")  # the dots in a table of contents


def _read_pdf(data: bytes, out: _Builder) -> None:
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as err:
        locked = "password" in str(err).lower()
        raise Unreadable("it is protected with a password" if locked else "it is damaged or not a real PDF") from None
    with contextlib.closing(pdf):
        for number in range(len(pdf)):
            if not out.check():
                return
            start = out.start(f"page {number + 1}")
            # A damaged page counts as a page without text.
            with (
                contextlib.suppress(pdfium.PdfiumError),
                contextlib.closing(pdf[number]) as page,
                contextlib.closing(page.get_textpage()) as text,
            ):
                out.add(_DOT_LEADER.sub(" ... ", text.get_text_bounded().replace("\ufffe", LINE_HYPHEN)))
            out.end(start)


# ---- Word -------------------------------------------------------------------------------------

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
_WRAPPERS = {_W + t for t in ("sdt", "sdtContent", "ins", "moveTo", "customXml", "smartTag")}
_WORD_SKIP = {_W + t for t in ("pPr", "rPr", "del", "moveFrom")} | {_FALLBACK}
_WORD_TEXT = {_W + "tab": "\t", _W + "br": "\n", _W + "cr": "\n", _W + "noBreakHyphen": "-"}


def _read_docx(data: bytes, out: _Builder) -> None:
    from docx import Document
    from docx.oxml import parse_xml

    document = Document(io.BytesIO(data))
    headings = {}
    for style in document.styles:
        name = (style.name or "").lower()
        if name == "title":
            headings[style.style_id] = 1
        elif name.startswith("heading ") and name[8:].isdigit():
            headings[style.style_id] = int(name[8:])

    for line in _word_blocks(document.element.body, headings):
        if not out.check():
            return
        out.add(line)
    for relation in document.part.rels.values():
        kind = relation.reltype.rsplit("/", 1)[-1]
        if kind not in ("footnotes", "endnotes") or relation.is_external:
            continue
        notes = [
            " ".join(_word_blocks(note, {})).strip()
            for note in parse_xml(relation.target_part.blob)
            if note.get(_W + "type") is None  # others are separator lines
        ]
        notes = [note for note in notes if note]
        if notes and out.check():
            out.add("\n".join(["", f"[{kind}]", *notes]))


def _unwrapped(element) -> Iterator:
    """Children of an element, looking through content controls and tracked insertions."""
    for child in element:
        if child.tag in _WRAPPERS:
            yield from _unwrapped(child)
        else:
            yield child


def _word_blocks(container, headings: dict[str, int]) -> Iterator[str]:
    for child in _unwrapped(container):
        if child.tag == _W + "p":
            text = _word_text(child).strip("\n")
            style = child.find(f"{_W}pPr/{_W}pStyle")
            level = headings.get(style.get(_W + "val")) if style is not None else None
            yield f"{'#' * min(level, 6)} {text}" if level and text.strip() else text
        elif child.tag == _W + "tbl":
            for row in _unwrapped(child):
                if row.tag == _W + "tr":
                    cells = (c for c in _unwrapped(row) if c.tag == _W + "tc")
                    yield table_row(" ".join(_word_blocks(cell, {})) for cell in cells)


def _word_text(element) -> str:
    parts: list[str] = []
    for child in element:
        if child.tag in _WORD_SKIP:
            continue
        if child.tag in (_W + "t", _M + "t"):  # text, or part of an equation
            parts.append(child.text or "")
        elif child.tag in _WORD_TEXT:
            parts.append(_WORD_TEXT[child.tag])
        elif child.tag == _W + "p":  # a paragraph inside a text box
            parts.append("\n" + _word_text(child))
        elif len(child):
            parts.append(_word_text(child))
    return "".join(parts)


def table_row(cells) -> str:
    return " | ".join(" ".join(cell.split()) for cell in cells)


# ---- PowerPoint ----------------------------------------------------------------------------------


_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_ALTERNATE = "{http://schemas.openxmlformats.org/markup-compatibility/2006}AlternateContent"


def _read_pptx(data: bytes, out: _Builder) -> None:
    from pptx import Presentation

    for number, slide in enumerate(Presentation(io.BytesIO(data)).slides, 1):
        if not out.check():
            return
        start = out.start(f"slide {number}")
        title = slide.shapes.title
        title = title.element if title is not None else None
        if title is not None and (text := " ".join(_slide_text(title).split())):
            out.add(f"# {text}")
        for text in _slide_texts(slide.shapes.element, title):
            out.add(text)
        if slide.has_notes_slide and (frame := slide.notes_slide.notes_text_frame) is not None and frame.text.strip():
            out.add("[speaker notes]\n" + frame.text)
        out.end(start)


def _slide_texts(container, title) -> Iterator[str]:
    for shape in container:
        if shape is title:
            continue
        if shape.tag == _P + "grpSp":
            yield from _slide_texts(shape, title)
        elif shape.tag == _ALTERNATE:  # the same shape for newer and older versions; take the first
            yield from _slide_texts(next(iter(shape), ()), title)
        elif shape.tag == _P + "graphicFrame":
            for row in shape.iter(_A + "tr"):
                yield table_row(_slide_text(cell) for cell in row.iter(_A + "tc"))
        elif shape.tag == _P + "sp" and (text := _slide_text(shape)).strip():
            yield text


def _slide_text(element) -> str:
    """The text of a shape or table cell, one line per paragraph."""
    paragraphs = []
    for paragraph in element.iter(_A + "p"):
        parts = ["\n" if e.tag == _A + "br" else e.text or "" for e in paragraph.iter(_A + "t", _M + "t", _A + "br")]
        paragraphs.append("".join(parts))
    return "\n".join(paragraphs)


# ---- Excel ------------------------------------------------------------------------------------------


def _read_xlsx(data: bytes, out: _Builder) -> None:
    from openpyxl import load_workbook

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with contextlib.closing(load_workbook(io.BytesIO(data), read_only=True, data_only=True)) as book:
            if not _has_formulas(data):
                _read_sheets(book, None, out)
                return
            # A second look at the file gives the formulas, for cells whose result was never saved.
            with contextlib.closing(load_workbook(io.BytesIO(data), read_only=True)) as formulas:
                _read_sheets(book, formulas, out)


def _has_formulas(data: bytes) -> bool:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        sheets = [name for name in archive.namelist() if name.startswith("xl/worksheets/")]
        return any(b"<f>" in xml or b"<f " in xml for xml in map(archive.read, sheets))


def _read_sheets(book, formulas, out: _Builder) -> None:
    for number, sheet in enumerate(book.worksheets, 1):
        if not out.check():
            return
        start = out.start(f"sheet {number}: {' '.join(sheet.title.split())}")
        sheet.reset_dimensions()  # the size stored in the file can be wrong
        rows = ((row, ()) for row in sheet.iter_rows(values_only=True))
        if formulas is not None:
            other = formulas.worksheets[number - 1]
            other.reset_dimensions()
            rows = zip(sheet.iter_rows(values_only=True), other.iter_rows(values_only=True), strict=False)
        for row_number, (values, written) in enumerate(rows, 1):
            if not out.check():
                break
            cells = [cell_text(value) for value in values]
            for column, formula in enumerate(written[: len(cells)]):
                formula = getattr(formula, "text", formula)  # formulas over several cells are objects
                if values[column] is None and isinstance(formula, str) and formula.startswith("="):
                    cells[column] = formula
                    out.note = "Cells that start with = are formulas whose result is not saved in the file."
            while cells and not cells[-1]:
                cells.pop()
            if cells:
                out.add(f"row {row_number}: {table_row(cells)}")
        out.end(start)


def cell_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value).upper()
    if isinstance(value, float):
        return f"{value:.15g}"
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == clock() else value.isoformat(" ", "seconds")
    return str(value)


# ---- Choosing and caching ------------------------------------------------------------------------

_Reader = Callable[[bytes, _Builder], None]
_READERS: dict[str, tuple[str, _Reader]] = {
    ".pdf": ("page", _read_pdf),
    ".docx": ("", _read_docx),
    ".pptx": ("slide", _read_pptx),
    ".xlsx": ("sheet", _read_xlsx),
    ".xlsm": ("sheet", _read_xlsx),
}


_OLD_FORMATS = {".doc": ".docx", ".ppt": ".pptx", ".xls": ".xlsx"}


def is_document(real: Path) -> bool:
    suffix = real.suffix.lower()
    return suffix in _READERS or suffix in _OLD_FORMATS


def _check_zip(data: bytes) -> None:
    """Refuses archives that would unpack to far more than they should."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            items = archive.infolist()
    except (zipfile.BadZipFile, ValueError, NotImplementedError):
        # Office files with a password are not zip archives.
        raise Unreadable("it is protected with a password, damaged, or not a real Office file") from None
    xml = sum(i.file_size for i in items if i.filename.lower().endswith((".xml", ".rels")))
    if sum(i.file_size for i in items) > UNZIPPED_MAX_BYTES or xml > UNZIPPED_XML_MAX_BYTES:
        raise Unreadable("it unpacks to too much data")


def _read_document(data: bytes, suffix: str, deadline: float) -> Content:
    unit, reader = _READERS[suffix]
    if suffix != ".pdf":
        _check_zip(data)
    out = _Builder(deadline)
    try:
        reader(data, out)
    except FileToolError:
        raise
    except Exception as err:  # the libraries raise many kinds of errors for damaged files
        raise Unreadable(f"it seems to be damaged ({type(err).__name__})") from err
    return Content(out.lines, len(data), unit, out.sections, out.cut, suffix == ".pdf", out.continued, out.note)


class ContentReader:
    """Reads files as text and remembers converted documents until they change. For one thread."""

    def __init__(self, max_bytes: int = CACHE_MAX_BYTES):
        self._max_bytes = max_bytes
        self._cache: OrderedDict[tuple, tuple[Content, int]] = OrderedDict()
        self._bytes = 0
        # Set by the helper process, see worker.py.
        self.opening: Callable[[tuple | None], None] = lambda key: None
        self.heavy: set[tuple] = set()

    def read(self, real: Path, deadline: float, max_text_bytes: int = TEXT_MAX_BYTES) -> Content:
        """The text of a checked file. Raises Unreadable when it has none."""
        suffix = real.suffix.lower()
        if suffix in _OLD_FORMATS:
            raise Unreadable(f"{suffix} is an old Office format. Save it as {_OLD_FORMATS[suffix]} to read it")
        handle, info = open_regular_file(real)
        with handle:
            document = is_document(real)
            limit = DOCUMENT_MAX_BYTES if document else max_text_bytes
            if info.st_size > limit:
                raise Unreadable(f"it is too large ({human_size(info.st_size)}, the limit is {human_size(limit)})")
            key = (str(real), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
            if key in self.heavy:
                raise Unreadable("opening it took too much memory or time")
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key][0]
            data = handle.read(limit + 1)
        risky = document or len(data) > 50_000
        if risky:
            self.opening(key)
        content = _read_document(data, suffix, deadline) if document else _read_text(data)
        if risky:
            self.opening(None)
        if document and time.monotonic() <= deadline:  # one cut short by the time limit is not kept
            self._put(key, content)
        return content

    def _put(self, key: tuple, content: Content) -> None:
        cost = sum(sys.getsizeof(line) + 8 for line in content.lines)
        if cost > self._max_bytes:
            return
        for old in [k for k in self._cache if k[0] == key[0]]:
            self._bytes -= self._cache.pop(old)[1]
        self._cache[key] = (content, cost)
        self._bytes += cost
        while self._bytes > self._max_bytes:
            self._bytes -= self._cache.popitem(last=False)[1][1]


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB"):
        if value < 1024:
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"
