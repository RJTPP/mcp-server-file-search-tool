"""The helper process: what happens when a file or a pattern goes out of control."""

import os
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from mcp_server_file_search_tool import worker
from mcp_server_file_search_tool.paths import FileToolError
from mcp_server_file_search_tool.worker import Worker

from .helpers import FolderCase, make_pdf, write

# About 2.4 GB when nothing stops it.
HEAVY_REGEX = "(?:a{3000}){3000}"


def make_heavy_pdf(path, levels=6):
    """A tiny PDF whose page draws a form ten times, which draws another one ten times, and so on."""
    make_pdf(path, [["x"]])
    names = range(10, 10 + levels)
    forms = ""
    for n in names:
        body = f"/F{n + 1} Do " * 10 if n + 1 in names else "BT /F1 1 Tf (aaaaaaaaaa) Tj ET"
        more = f"/XObject << /F{n + 1} {n + 1} 0 R >>" if n + 1 in names else "/Font << /F1 3 0 R >>"
        forms += f"{n} 0 obj\n<< /Type /XObject /Subtype /Form /BBox [0 0 600 800] /Resources << {more} >> /Length {len(body)} >>\nstream\n{body}\nendstream\nendobj\n"
    page = "/F10 Do"
    data = (
        "%PDF-1.4\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
        "2 0 obj\n<< /Type /Pages /Kids [5 0 R] /Count 1 >>\nendobj\n"
        "3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n"
        f"4 0 obj\n<< /Length {len(page)} >>\nstream\n{page}\nendstream\nendobj\n"
        "5 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents 4 0 R /Resources << /XObject << /F10 10 0 R >> >> >>\nendobj\n"
        f"{forms}trailer\n<< /Size 30 /Root 1 0 R >>\n%%EOF\n"
    )
    return write(path, data)


class WorkerCase(FolderCase):
    def worker(self, memory_limit=worker.MEMORY_LIMIT, **settings) -> Worker:
        made = Worker(self.tools(**settings).settings, memory_limit)
        self.addCleanup(made.close)
        return made


class Ordinary(WorkerCase):
    def test_answers_and_errors(self):
        files = self.worker()
        self.assertIn("docs/", files.call("list_folder"))
        self.assertEqual(files.call("read_file", "docs/readme.md"), self.files.read_file("docs/readme.md"))
        with self.assertRaisesRegex(FileToolError, "looks like a secret"):
            files.call("read_file", "docs/.env")
        with self.assertRaises(RuntimeError):
            files.call("read_file", "docs/readme.md", None)
        self.assertIn("docs/", files.call("list_folder"), "still works after an unexpected error")

    def test_many_at_once(self):
        files = self.worker()
        make_pdf(self.docs / "a.pdf", [["hello pdf"]])
        with ThreadPoolExecutor(8) as pool:
            answers = list(
                pool.map(
                    lambda i: files.call("search_files", "hello", f"docs/{('a.pdf', 'readme.md')[i % 2]}"), range(40)
                )
            )
        for i, answer in enumerate(answers):
            self.assertIn(("hello pdf", "Hello world")[i % 2], answer)

    def test_code_in_the_current_folder_is_not_used(self):
        write(self.base / "cwd/regex.py", "raise SystemExit('planted')")
        before = os.getcwd()
        self.addCleanup(os.chdir, before)
        os.chdir(self.base / "cwd")
        self.assertIn("docs/", self.worker().call("list_folder"))

    def test_starts_again_after_a_crash(self):
        files = self.worker()
        files.call("list_folder")
        files.process.kill()
        files.process.wait()
        self.assertIn("docs/", files.call("list_folder"))

    def test_close_ends_the_process(self):
        files = self.worker()
        files.start()
        process = files.process
        files.close()
        self.assertIsNotNone(process.returncode)


class OutOfControl(WorkerCase):
    def test_regex_that_needs_too_much_memory(self):
        files = self.worker(memory_limit=300_000_000)
        with self.assertRaisesRegex(FileToolError, "too much memory"):
            files.call("search_files", HEAVY_REGEX, "docs", "", True)
        with self.assertRaisesRegex(FileToolError, "too much memory"):
            files.call("search_files", "(?R)a", "docs/readme.md", "", True)
        self.assertIn("docs/", files.call("list_folder"))

    def test_file_that_needs_too_much_memory_is_skipped_next_time(self):
        make_heavy_pdf(self.docs / "heavy.pdf")
        files = self.worker(memory_limit=150_000_000)
        with self.assertRaisesRegex(
            FileToolError, "while opening 'docs/heavy.pdf' because it needed too much memory"
        ) as caught:
            files.call("search_files", "hello")
        self.assertNotIn(str(self.base), str(caught.exception))
        out = files.call("search_files", "hello")
        self.assertIn("Hello world", out)
        self.assertIn("docs/heavy.pdf (opening it took too much memory or time)", out)

    def test_file_that_takes_too_long(self):
        # Python cannot interrupt this step, and its time grows with the square of the length.
        write(self.docs / "marks.txt", "a" + "\u0316\u0301" * 400_000)
        files = self.worker(time_limit=1)
        started = time.monotonic()
        with mock.patch.object(worker, "GRACE_SECONDS", 1), self.assertRaisesRegex(FileToolError, "took too long"):
            files.call("read_file", "docs/marks.txt")
        self.assertLess(time.monotonic() - started, 6)
        self.assertIn("Hello world", files.call("search_files", "hello"))

    @unittest.skipIf(sys.platform == "win32", "needs the system's alarm")
    def test_ends_itself_when_nobody_watches(self):
        write(self.docs / "marks.txt", "a" + "\u0316\u0301" * 800_000)
        files = self.worker(time_limit=1)
        files.start()
        worker.pickle.dump(("read_file", ("docs/marks.txt",), set()), files.process.stdin)
        files.process.stdin.flush()
        self.assertLess(files.process.wait(30), 0)
