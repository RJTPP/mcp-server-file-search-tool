"""PDF, Word, PowerPoint and Excel files, including damaged and protected ones."""

import datetime
import io
import os
import re
import time
import zipfile
from unittest import mock

from docx import Document
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import parse_xml
from openpyxl import Workbook
from openpyxl.worksheet.formula import ArrayFormula
from pptx import Presentation
from pptx.util import Inches

from mcp_server_file_search_tool import documents
from mcp_server_file_search_tool.paths import FileToolError

from .helpers import FolderCase, make_pdf, write

LOCKED_PDF = os.path.join(os.path.dirname(__file__), "data", "password.pdf")
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


class Pdf(FolderCase):
    def setUp(self):
        super().setUp()
        make_pdf(
            self.docs / "report.pdf",
            [["Annual report", "Revenue grew in the"], ["second quarter", "of the year"], [], ["Last page"]],
        )

    def test_read(self):
        out = self.files.read_file("docs/report.pdf")
        self.assertIn("docs/report.pdf (4 pages, 6 lines, ", out)
        self.assertIn(
            "--- page 1 ---\n1: Annual report\n2: Revenue grew in the\n--- page 2 ---\n3: second quarter", out
        )
        self.assertIn("--- page 3 (no text) ---\n--- page 4 ---\n6: Last page", out)

    def test_pages(self):
        out = self.files.read_file("docs/report.pdf", "2-3")
        self.assertIn("second quarter", out)
        self.assertNotIn("Annual", out)
        self.assertNotIn("Last page", out)
        self.assertNotIn("There is more", out)
        self.assertIn("Last page", self.files.read_file("docs/report.pdf", "4-99"))
        self.assertIn("--- page 1 (continued) ---\n2:", self.files.read_file("docs/report.pdf", "", 2))
        for pages in ("5", "0", "3-2", "two"):
            with self.assertRaises(FileToolError):
                self.files.read_file("docs/report.pdf", pages)
        with self.assertRaises(FileToolError):
            self.files.read_file("docs/report.pdf", "1", 2)

    def test_dots_in_a_table_of_contents(self):
        make_pdf(self.docs / "toc.pdf", [["1 Introduction" + " ." * 30 + " 4", "Wait... what?"]])
        self.assertIn("1: 1 Introduction ... 4\n2: Wait... what?", self.files.read_file("docs/toc.pdf"))

    def test_search_gives_the_page(self):
        out = self.files.search_files("quarter", "docs", context_lines=0)
        self.assertIn("## docs/report.pdf (4 pages)\n[page 2]\n3: second quarter", out)

    def test_phrase_over_two_lines_and_pages(self):
        self.assertIn(
            "2 matching lines in 1 file", self.files.search_files("GREW in  the second quarter", context_lines=0)
        )
        self.assertIn("No matches", self.files.search_files("annual revenue"))

    def test_word_split_with_a_hyphen(self):
        # PDFium returns this mark for a hyphen at the end of a line.
        content = documents.Content([f"good infor{documents.LINE_HYPHEN}mation", "well-known"], 1, wraps=True)
        with mock.patch.object(self.files.reader, "read", return_value=content):
            for query in ("information", "infor-mation", "well-known"):
                self.assertIn("1 matching line ", self.files.search_files(query, "docs/report.pdf"), query)
            self.assertIn("No matches", self.files.search_files("wellknown", "docs/report.pdf"))
            self.assertIn("infor-mation", self.files.read_file("docs/report.pdf"))

    def test_scanned(self):
        make_pdf(self.docs / "scan.pdf", [[], []])
        self.assertIn("2 pages but no text", self.files.read_file("docs/scan.pdf"))
        self.assertIn("could not be searched: docs/scan.pdf", self.files.search_files("zzz"))

    def test_password(self):
        with open(LOCKED_PDF, "rb") as f:
            write(self.docs / "locked.pdf", f.read())
        with self.assertRaisesRegex(FileToolError, "protected with a password"):
            self.files.read_file("docs/locked.pdf")
        self.assertIn("docs/locked.pdf (it is protected with a password)", self.files.search_files("zzz"))


class Word(FolderCase):
    def save(self, document) -> None:
        document.save(str(self.docs / "letter.docx"))

    def test_text_tables_and_headings(self):
        document = Document()
        document.add_heading("Plan", 1)
        document.add_paragraph("First paragraph")
        table = document.add_table(2, 2)
        for cell, text in zip(
            (c for row in table.rows for c in row.cells), ("Name", "Cost", "Desk", "90"), strict=False
        ):
            cell.text = text
        document.add_paragraph("After the table")
        self.save(document)
        out = self.files.read_file("docs/letter.docx")
        self.assertIn("1: # Plan\n2: First paragraph\n3: Name | Cost\n4: Desk | 90\n5: After the table", out)
        self.assertIn("4: Desk | 90", self.files.search_files("desk"))

    def test_text_that_is_easy_to_miss(self):
        document = Document()
        body = document.element.body
        for xml in (
            f"<w:sdt {W}><w:sdtContent><w:p><w:r><w:t>in a form field</w:t></w:r></w:p></w:sdtContent></w:sdt>",
            f"<w:p {W}><w:ins w:id='1' w:author='a'><w:r><w:t>tracked addition</w:t></w:r></w:ins>"
            f"<w:del w:id='2' w:author='a'><w:r><w:delText>removed</w:delText></w:r></w:del></w:p>",
            f"<w:p {W}><w:pPr><w:tabs><w:tab w:val='left' w:pos='720'/></w:tabs></w:pPr>"
            f"<w:hyperlink><w:r><w:t>a link</w:t><w:tab/><w:t>tabbed</w:t></w:r></w:hyperlink></w:p>",
        ):
            body.insert(len(body) - 1, parse_xml(xml))
        self.save(document)
        out = self.files.read_file("docs/letter.docx")
        self.assertIn("1: in a form field\n2: tracked addition\n3: a link\ttabbed", out)
        self.assertNotIn("removed", out)

    def test_equations_and_footnotes(self):
        document = Document()
        math = 'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'
        document.element.body.insert(
            0,
            parse_xml(
                f"<w:p {W} {math}><w:r><w:t>Cost = </w:t></w:r><m:oMath><m:r><m:t>2x</m:t></m:r></m:oMath></w:p>"
            ),
        )
        notes = (
            f"<w:footnotes {W}><w:footnote w:type='separator' w:id='0'><w:p/></w:footnote>"
            "<w:footnote w:id='1'><w:p><w:r><w:t>See the annex</w:t></w:r></w:p></w:footnote></w:footnotes>"
        )
        kind = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes"
        part = Part(PackURI("/word/footnotes.xml"), "application/xml", notes.encode(), document.part.package)
        document.part.relate_to(part, kind)
        self.save(document)
        out = self.files.read_file("docs/letter.docx")
        self.assertIn("1: Cost = 2x", out)
        self.assertIn("[footnotes]\n4: See the annex", out)

    def test_long_paragraph_is_not_cut(self):
        document = Document()
        document.add_paragraph("word " * 600 + "the very end")
        self.save(document)
        self.assertIn("the very end", self.files.read_file("docs/letter.docx"))
        self.assertIn("1 matching line ", self.files.search_files("very end", "docs/letter.docx"))


class Slides(FolderCase):
    def test_text_tables_groups_and_notes(self):
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[5])
        slide.shapes.title.text = "Launch"
        group = slide.shapes.add_group_shape()
        group.shapes.add_textbox(0, 0, Inches(1), Inches(1)).text_frame.text = "Grouped text"
        table = slide.shapes.add_table(1, 2, 0, 0, Inches(2), Inches(1)).table
        table.cell(0, 0).text, table.cell(0, 1).text = "June", "Ready"
        slide.notes_slide.notes_text_frame.text = "Say hello"
        deck.slides.add_slide(deck.slide_layouts[6])
        deck.save(str(self.docs / "deck.pptx"))
        out = self.files.read_file("docs/deck.pptx")
        self.assertIn("(2 slides, ", out)
        self.assertIn(
            "--- slide 1 ---\n1: # Launch\n2: Grouped text\n3: June | Ready\n4: [speaker notes]\n5: Say hello", out
        )
        self.assertIn("--- slide 2 (no text) ---", out)
        self.assertIn("[slide 1]\n5: Say hello", self.files.search_files("say hello", context_lines=0))

    def test_text_that_is_easy_to_miss(self):
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[5])
        slide.shapes.title.text = "Title"
        box = slide.shapes.add_textbox(0, 0, Inches(1), Inches(1))
        box.text_frame.text = "Same number as the title"
        box.element.nvSpPr.cNvPr.set("id", str(slide.shapes.title.shape_id))
        newer = slide.shapes.add_textbox(0, 0, Inches(1), Inches(1))
        newer.text_frame.text = "Newer version"
        mc = "http://schemas.openxmlformats.org/markup-compatibility/2006"
        wrapper = parse_xml(f'<mc:AlternateContent xmlns:mc="{mc}"><mc:Choice/><mc:Fallback/></mc:AlternateContent>')
        slide.shapes.element.append(wrapper)
        wrapper[0].append(newer.element)
        deck.save(str(self.docs / "deck.pptx"))
        out = self.files.read_file("docs/deck.pptx")
        self.assertIn("1: # Title\n2: Same number as the title\n3: Newer version", out)


class Sheets(FolderCase):
    def test_rows_and_values(self):
        book = Workbook()
        sheet = book.active
        sheet.title = "Sales"
        sheet.append(["Month", "Total", "Paid"])
        sheet.append([datetime.datetime(2026, 5, 1), 0.1 + 0.2, True])
        sheet["B5"] = "two\nlines"
        other = book.create_sheet("Costs")
        other["A1"] = "Rent"
        book.save(str(self.docs / "book.xlsx"))
        out = self.files.read_file("docs/book.xlsx")
        self.assertIn(
            "--- sheet 1: Sales ---\n1: row 1: Month | Total | Paid\n2: row 2: 2026-05-01 | 0.3 | TRUE\n3: row 5:  | two lines",
            out,
        )
        self.assertIn("--- sheet 2: Costs ---\n4: row 1: Rent", out)
        self.assertNotIn("Sales", self.files.read_file("docs/book.xlsx", "2"))
        self.assertIn("[sheet 2: Costs]\n4: row 1: Rent", self.files.search_files("rent", context_lines=0))
        os.rename(self.docs / "book.xlsx", self.docs / "book.xlsm")
        self.assertIn("sheet 1: Sales", self.files.read_file("docs/book.xlsm"))

    def test_formulas_without_a_saved_result(self):
        book = Workbook()
        book.active.append(["Jan", 1000, 600, "=B1-C1"])
        book.active["B2"] = "=SUM(B1:B1)"
        book.active["D3"] = ArrayFormula("D3:D3", "=SUM(B1:C1*1)")
        book.save(str(self.docs / "made.xlsx"))  # like most tools that write Excel files, saves no results
        out = self.files.read_file("docs/made.xlsx")
        self.assertIn("row 1: Jan | 1000 | 600 | =B1-C1\n", out)
        self.assertIn("row 2:  | =SUM(B1:B1)\n", out)
        self.assertIn("=SUM(B1:C1*1)", out)
        self.assertIn("formulas whose result is not saved", out)

    def test_formula_with_a_saved_result(self):
        book = Workbook()
        book.active["A1"] = "=6*7"
        book.save(str(self.docs / "made.xlsx"))
        with zipfile.ZipFile(self.docs / "made.xlsx") as old, zipfile.ZipFile(self.docs / "saved.xlsx", "w") as new:
            for name in old.namelist():
                new.writestr(name, re.sub(rb"<v></v>|<v ?/>", b"<v>42</v>", old.read(name)))
        out = self.files.read_file("docs/saved.xlsx")
        self.assertIn("row 1: 42", out)
        self.assertNotIn("not saved", out)

    def test_wide_row_is_not_cut(self):
        book = Workbook()
        book.active.append([f"column{i}" for i in range(400)])
        book.save(str(self.docs / "wide.xlsx"))
        self.assertIn("column399", self.files.read_file("docs/wide.xlsx"))


class Trouble(FolderCase):
    def test_damaged_files(self):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("hello.xml", "<a/>")
        for suffix in ("pdf", "docx", "pptx", "xlsx"):
            for content in (b"", b"not a document", archive.getvalue()):
                write(self.docs / f"bad.{suffix}", content)
                with self.assertRaisesRegex(FileToolError, "cannot be read: it"):
                    self.files.read_file(f"docs/bad.{suffix}")
        self.assertIn("Files that could not be searched: docs/bad.docx", self.files.search_files("zzz"))

    def test_old_office_files(self):
        write(self.docs / "old.doc", b"\xd0\xcf\x11\xe0" + b"\x00" * 50)
        with self.assertRaisesRegex(FileToolError, "Save it as .docx"):
            self.files.read_file("docs/old.doc")
        self.assertIn("docs/old.doc (.doc is an old Office format", self.files.search_files("zzz"))

    def test_out_of_time_is_not_reported_as_something_else(self):
        make_pdf(self.docs / "a.pdf", [["one"], ["two"], ["three"]])
        content = documents.Content(
            ["one"], 9, "page", [documents.Section("page 1", 0)], "the time limit was reached", True
        )
        with mock.patch.object(self.files.reader, "read", return_value=content):
            for args in (("3",), ("", 50)):
                with self.assertRaisesRegex(
                    FileToolError, "was not reached: only the first 1 .* because the time limit"
                ):
                    self.files.read_file("docs/a.pdf", *args)
            self.assertIn("The end of this file is missing", self.files.read_file("docs/a.pdf"))
            content.lines[:] = [""]
            with self.assertRaisesRegex(FileToolError, "No text .* because the time limit"):
                self.files.read_file("docs/a.pdf")

    def test_zip_bomb(self):
        with zipfile.ZipFile(self.docs / "bomb.docx", "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("word/document.xml", b" " * (documents.UNZIPPED_XML_MAX_BYTES + 1))
        with self.assertRaisesRegex(FileToolError, "too much data"):
            self.files.read_file("docs/bomb.docx")

    def test_too_large(self):
        with open(self.docs / "huge.pdf", "wb") as f:
            f.truncate(documents.DOCUMENT_MAX_BYTES + 1)
        with self.assertRaisesRegex(FileToolError, "too large"):
            self.files.read_file("docs/huge.pdf")


class Memory(FolderCase):
    def test_converted_once_until_the_file_changes(self):
        path = make_pdf(self.docs / "a.pdf", [["first version"]])
        with mock.patch.object(documents, "_read_document", wraps=documents._read_document) as convert:
            self.files.read_file("docs/a.pdf")
            self.files.search_files("version", "docs/a.pdf")
            self.assertEqual(convert.call_count, 1)
            make_pdf(path, [["second version!"]])
            self.assertIn("second version", self.files.read_file("docs/a.pdf"))
            self.assertEqual(convert.call_count, 2)

    def test_size_is_limited(self):
        reader = documents.ContentReader(max_bytes=250)
        for name in "abcd":
            reader.read(make_pdf(self.docs / f"{name}.pdf", [["some text " * 5]]), time.monotonic() + 5)
        self.assertEqual(len(reader._cache), 2)
        self.assertLessEqual(reader._bytes, 250)

    def test_cut_short_by_the_time_limit_is_not_kept(self):
        path = make_pdf(self.docs / "a.pdf", [["one"], ["two"]])
        self.assertTrue(self.files.reader.read(path, time.monotonic() - 1).cut)
        self.assertFalse(self.files.reader.read(path, time.monotonic() + 5).cut)
