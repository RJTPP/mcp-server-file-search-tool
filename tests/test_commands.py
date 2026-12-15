"""What each command returns for ordinary files, and how it says that there is more."""

import os
import time
import unicodedata

from mcp_server_file_search_tool import tools
from mcp_server_file_search_tool.paths import FileToolError
from mcp_server_file_search_tool.walk import glob_to_regex

from .helpers import FolderCase, write


class List(FolderCase):
    def test_top_level(self):
        out = self.tools([str(self.docs), str(self.base / "gone")]).list_folder()
        self.assertIn("docs/", out)
        self.assertIn("Not available: 'gone' is missing", out)

    def test_one_level(self):
        out = self.files.list_folder("docs")
        self.assertIn("guide/", out)
        self.assertIn("readme.md  38 B", out)
        self.assertNotIn("intro.md", out)
        self.assertIn("1 ignored", out)

    def test_tree(self):
        lines = self.files.list_folder("docs", 3).split("\n")
        at = lines.index("guide/")
        self.assertEqual(lines[at + 1], "  deep/")
        self.assertTrue(lines[at + 2].startswith("    notes.txt"))
        self.assertTrue(lines[at + 3].startswith("  intro.md"))

    def test_folders_at_the_last_level(self):
        self.assertIn("Folders at level 2 are shown without", self.files.list_folder("docs", 2))
        self.assertNotIn("without their contents", self.files.list_folder("docs", 3))

    def test_too_many(self):
        for i in range(tools.LIST_MAX_ENTRIES + 5):
            write(self.docs / f"many/f{i:03}.txt")
        self.assertIn("Only the first 200 entries are shown", self.files.list_folder("docs/many"))

    def test_name_with_a_line_break(self):
        write(self.docs / "odd/a\nNote: fake", "x")
        self.assertNotIn("\nNote: fake", self.files.list_folder("docs/odd"))

    def test_ways_to_write_the_top_level(self):
        for path in ("", ".", "/", "./", "./.", ".//.", " "):
            self.assertIn("Shared folders", self.files.list_folder(path), path)

    def test_shown_names_can_be_opened(self):
        for name in (
            "Devis n\u00b0\u00a05.txt",
            "Shot 1.02\u202fPM.txt",
            "\U0001f468\u200d\U0001f469.txt",
            "ends in space ",
        ):
            write(self.docs / "names" / name, "found\n")
            self.assertIn(name, self.files.list_folder("docs/names"))
            self.assertIn("found", self.files.read_file(f"docs/names/{name}"), repr(name))
        self.assertIn("Hello", self.files.read_file(" docs/readme.md "))


class Find(FolderCase):
    def test_names_and_paths(self):
        out = self.files.find_files("*.MD")
        self.assertIn("docs/readme.md", out)
        self.assertIn("docs/guide/intro.md", out)
        self.assertNotIn("hidden.md", out)
        for pattern in ("docs/**/*.txt", "guide/**"):
            self.assertIn("docs/guide/deep/notes.txt", self.files.find_files(pattern))
        self.assertIn("docs/guide/deep/\n", self.files.find_files("deep") + "\n")

    def test_nothing_and_bad_input(self):
        self.assertIn('Nothing matches "*.zip"', self.files.find_files("*.zip"))
        for pattern in ("", "*" * 20, "[z-a]"):
            with self.assertRaises(FileToolError):
                self.files.find_files(pattern)
        with self.assertRaises(FileToolError):
            self.files.find_files("*", "docs/readme.md")

    def test_newest_first(self):
        for name, age in (("old", 300), ("new", 100), ("middle", 200)):
            os.utime(write(self.docs / f"dated/{name}.log"), (time.time() - age,) * 2)
        out = self.files.find_files("*", "docs/dated", sort="modified", max_results=2)
        self.assertLess(out.index("new.log"), out.index("middle.log"))
        self.assertNotIn("old.log", out)
        self.assertIn("Only the newest 2 are shown", out)

    def test_accents_in_either_encoding(self):
        write(self.docs / unicodedata.normalize("NFD", "café.txt"), "menu\n")
        composed = unicodedata.normalize("NFC", "café.txt")
        self.assertIn("1 match ", self.files.find_files(composed))
        self.assertIn("menu", self.files.read_file(f"docs/{composed}"))

    def test_folder_shared_inside_another(self):
        nested = self.tools(
            [str(self.docs), str(self.docs / "guide"), str(self.docs / ".ssh"), str(self.docs / "node_modules")]
        )
        self.assertIn("1 match ", nested.find_files("intro.md"))
        self.assertIn("node_modules/pkg/index.js", nested.find_files("index.js"))
        write(self.docs / ".b/c/only.txt")
        three = self.tools([str(self.docs), str(self.docs / ".b"), str(self.docs / ".b/c")])
        self.assertIn("1 match ", three.find_files("only.txt"))

    def test_globs(self):
        for pattern, text, expected in (
            ("*.py", "a.py", True), ("*.py", "x/a.py", False), ("src/**/*.py", "src/a.py", True),
            ("src/**/*.py", "src/x/y/a.py", True), ("[!a]*", "b", True), ("[!a]*", "a", False),
            ("f[0-9].txt", "F7.TXT", True), ("a[b", "a[b", True), ("a[]b]c", "a]c", True), ("a[!b]c", "a/c", False),
        ):  # fmt: skip
            self.assertEqual(bool(glob_to_regex(pattern).fullmatch(text)), expected, (pattern, text))


class Search(FolderCase):
    def test_lines_and_context(self):
        out = self.files.search_files("todo")
        self.assertIn("## docs/readme.md\n2- Hello world\n3: TODO: write more", out)
        self.assertIn("2 matching lines in 2 files", out)
        for absent in ("in deps", "hidden TODO"):
            self.assertNotIn(absent, out)
        self.assertEqual(out.count("write more"), 1, "a link to the same file is not searched again")

    def test_plain_text_and_regex(self):
        write(self.docs / "code.py", "x = a.b(c)\nx = aXb(c)\n")
        self.assertIn("1 matching line ", self.files.search_files("a.b(c)", "docs/code.py"))
        self.assertIn("2 matching lines", self.files.search_files(r"a.b\(c", "docs/code.py", use_regex=True))
        self.assertIn("No matches", self.files.search_files("todo", case_sensitive=True))
        self.assertIn("1 file searched", self.files.search_files("todo", file_pattern="*.txt"))
        for query, use_regex in (("", False), ("(", True), ("x" * 301, False)):
            with self.assertRaises(FileToolError):
                self.files.search_files(query, use_regex=use_regex)

    def test_slow_regex_stops(self):
        write(self.docs / "a.txt", "a" * 40 + "b\n")
        started = time.monotonic()
        out = self.tools(time_limit=1).search_files("(a|a)+$", "docs/a.txt", use_regex=True)
        self.assertLess(time.monotonic() - started, 4)
        self.assertIn("time limit was reached", out)

    def test_limits(self):
        write(self.docs / "hits.txt", "".join(f"hit {i}\n" for i in range(60)))
        out = self.files.search_files("hit", "docs")
        self.assertIn(
            "Only the first 20 matches are shown for these files; search one by itself for the rest: docs/hits.txt", out
        )
        self.assertIn("60 matching lines", self.files.search_files("hit", "docs/hits.txt"))
        self.assertIn("Stopped at 5 matching lines", self.files.search_files("hit", max_results=5))
        for i in range(30):
            write(self.docs / f"wide/{i}.txt", f"needle {'w' * 400}\n")
        out = self.tools(max_output_chars=2000).search_files("needle", "docs/wide")
        self.assertIn("output limit was reached", out)
        self.assertIn("</search_results>", out)

    def test_long_line_is_cut_around_the_match(self):
        write(self.docs / "min.js", "x" * 5000 + "NEEDLE" + "y" * 4000)
        out = self.files.search_files("needle", "docs/min.js")
        self.assertIn("NEEDLE", out)
        self.assertIn("[line cut, 1,000 characters]", out)
        self.assertIn("2 matching lines", self.files.search_files("xneedley", "docs/min.js"), "found over the split")
        self.assertIn(
            "1 matching line ", self.files.search_files("^x+NEEDLEy+$", "docs/min.js", use_regex=True, max_results=1)
        )

    def test_long_line_is_searched_and_read_to_its_end(self):
        words = " ".join(f"word{i}" for i in range(4000))
        write(self.docs / "one.json", words + "\nsecond line\n")
        out = self.files.search_files("word3999", "docs/one.json", context_lines=0)
        line = int(out.split("## docs/one.json\n")[1].split(":")[0])
        self.assertIn("word3999", self.files.read_file("docs/one.json", "", line, line))
        text, start = "", 1
        files = self.tools(max_output_chars=5000)
        while start:
            out = files.read_file("docs/one.json", "", start)
            self.assertIn("line numbers differ", out)
            text += "".join(row.split(": ", 1)[1] for row in out.split("\n") if row.lstrip()[:1].isdigit())
            start = int(out.split("start_line=")[1].split(")")[0]) if "There is more" in out else 0
        self.assertEqual(text, words + "second line")

    def test_count_is_what_is_shown(self):
        write(self.docs / "wide.txt", ("needle " + "w" * 300 + "\n") * 100)
        out = self.tools(max_output_chars=2000).search_files("needle", "docs/wide.txt")
        shown = sum(": needle" in row for row in out.split("\n"))
        self.assertIn(f"At least {shown} matching lines", out)
        self.assertLess(len(out), 2600)

    def test_spaces_that_look_the_same(self):
        write(self.docs / "nbsp.txt", "notice\u00a0period\n")
        self.assertIn("1 matching line ", self.files.search_files("notice period"))

    def test_large_text_file_is_searched_only_by_its_own_path(self):
        write(self.docs / "big.log", "needle\n" + "z" * 99 * 1000 * 60)
        self.assertIn("1 text file over", self.files.search_files("needle", "docs"))
        self.assertIn("1 matching line", self.files.search_files("needle", "docs/big.log"))


class Read(FolderCase):
    def test_small_file(self):
        out = self.files.read_file("docs/readme.md")
        self.assertTrue(out.startswith("docs/readme.md (3 lines, 38 B)\n<file_content"), out)
        self.assertIn("1: # Readme\n2: Hello world\n3: TODO: write more\n</file_content>", out)
        self.assertNotIn("Note:", out)

    def test_parts(self):
        write(self.docs / "long.txt", "".join(f"line {i}\n" for i in range(1, 3001)))
        out = self.tools(max_output_chars=100_000).read_file("docs/long.txt")
        self.assertIn("lines 1-2,000", out)
        self.assertIn('files_read(path="docs/long.txt", start_line=2001)', out)
        out = self.files.read_file("docs/long.txt", start_line=2001)
        self.assertIn("3000: line 3000", out)
        self.assertNotIn("There is more", out)
        self.assertIn("10: line 10\n11: line 11\n</file", self.files.read_file("docs/long.txt", "", 10, 11))

    def test_output_limit(self):
        write(self.docs / "wide.txt", ("w" * 900 + "\n") * 50)
        out = self.tools(max_output_chars=4000).read_file("docs/wide.txt", "", 1, 20)
        self.assertIn("start_line=5, end_line=20)", out)
        self.assertLess(len(out), 4500)

    def test_lines_match_an_editor(self):
        # Form feeds and unusual separators are not line breaks in editors.
        write(self.docs / "odd.txt", "one\x0c still one\r\ntwo\u2028still two\rthree")
        self.assertIn("(3 lines", self.files.read_file("docs/odd.txt"))

    def test_encodings(self):
        write(self.docs / "bom.txt", b"\xef\xbb\xbfhello\nbad \xff byte\n")
        self.assertIn("1: hello\n2: bad \ufffd byte", self.files.read_file("docs/bom.txt"))
        write(self.docs / "old.txt", "café au lait\n".encode("latin-1"))
        self.assertIn("1 matching line ", self.files.search_files("CAFÉ"))
        write(self.docs / "windows.txt", "wide text\n".encode("utf-16"))
        self.assertIn("1: wide text", self.files.read_file("docs/windows.txt"))

    def test_messages(self):
        write(self.docs / "empty.txt")
        self.assertIn("has no text", self.files.read_file("docs/empty.txt"))
        for args, text in (
            (("docs/image.bin",), "binary file"),
            (("docs/guide",), "is a folder"),
            ((".",), "path of a file"),
            (("docs/readme.md", "", 9), "has 3 lines"),
            (("docs/readme.md", "", 3, 2), "before start_line"),
            (("docs/readme.md", "1"), "has no pages"),
            (("nope/readme.md",), "Start the path with one of: docs, other"),
        ):
            with self.assertRaisesRegex(FileToolError, text):
                self.files.read_file(*args)
