"""The server as an app sees it: in memory, and as a real process over stdio."""

import asyncio
import contextlib
import io
import sys

from mcp import Client, StdioServerParameters

from mcp_server_file_search_tool import __version__, cli
from mcp_server_file_search_tool.server import build_server

from .helpers import FolderCase, make_pdf


class InMemory(FolderCase):
    def call(self, name, **arguments):
        async def run():
            async with Client(build_server(self.files.settings)) as client:
                return await client.call_tool(name, arguments)

        result = asyncio.run(run())
        return result.is_error, result.content[0].text

    def test_tools(self):
        async def run():
            async with Client(build_server(self.files.settings)) as client:
                return client.instructions, (await client.list_tools()).tools

        instructions, listed = asyncio.run(run())
        self.assertIn("docs, other", instructions)
        self.assertEqual([t.name for t in listed], ["files_list", "files_find", "files_search", "files_read"])
        for tool in listed:
            self.assertTrue(tool.annotations.read_only_hint)
            self.assertIsNone(tool.output_schema)
            for name, schema in tool.input_schema["properties"].items():
                self.assertTrue(schema.get("description"), f"{tool.name}.{name} has no description")

    def test_every_tool(self):
        for name, arguments, text in (
            ("files_list", {}, "docs/"),
            ("files_find", {"pattern": "*.csv", "sort": "modified"}, "other/data.csv"),
            ("files_search", {"query": "T.DO", "regex": True, "max_results": "5"}, "TODO: write more"),
            ("files_read", {"path": "docs/readme.md", "start_line": 2, "end_line": 2}, "2: Hello world"),
        ):
            failed, out = self.call(name, **arguments)
            self.assertFalse(failed, out)
            self.assertIn(text, out)

    def test_errors_reach_the_model(self):
        failed, out = self.call("files_read", path="docs/.env")
        self.assertTrue(failed)
        self.assertIn("looks like a secret", out)
        failed, out = self.call("files_list", depth=99)
        self.assertTrue(failed)


class Process(FolderCase):
    def test_over_stdio(self):
        make_pdf(self.docs / "a.pdf", [["hello from a pdf"]])
        server = StdioServerParameters(
            command=sys.executable, args=["-m", "mcp_server_file_search_tool", str(self.docs)]
        )

        async def run(mode):
            async with asyncio.timeout(60), Client(server, mode=mode) as client:
                calls = [client.call_tool("files_search", {"query": "hello"}) for _ in range(8)]
                return client.server_info, [r.content[0].text for r in await asyncio.gather(*calls)]

        for mode in ("auto", "legacy"):
            info, answers = asyncio.run(run(mode))
            self.assertEqual(info.version, __version__)
            self.assertEqual(len(set(answers)), 1)
            self.assertIn("[page 1]", answers[0])


class StartCommand(FolderCase):
    def start(self, *args):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), contextlib.redirect_stdout(errors):
            try:
                return cli.settings_from(args), errors.getvalue()
            except SystemExit as stop:
                return stop.code, errors.getvalue()

    def test_options(self):
        settings, _ = self.start(
            str(self.docs), "--show-hidden", "--hide", "*.csv", "--hide", "private", "--time-limit", "30"
        )
        self.assertTrue(settings.rules.show_hidden)
        self.assertEqual(settings.rules.hide, ("*.csv", "private"))
        self.assertEqual(settings.time_limit, 30)

    def test_folder_problems(self):
        self.assertEqual(self.start()[0], 2)
        code, message = self.start(str(self.base / "gone"))
        self.assertEqual(code, 2)
        self.assertIn("'gone' is missing", message)
        settings, message = self.start(str(self.base / "gone"), str(self.docs))
        self.assertEqual([r.name for r in settings.roots], ["docs"])
        self.assertIn("'gone' is missing", message)
        self.assertEqual(self.start(str(self.docs), "--time-limit", "0")[0], 2)

    def test_names_to_hide(self):
        self.assertEqual(self.start(str(self.docs), "--hide", "private/")[0].rules.hide, ("private",))
        code, message = self.start(str(self.docs), "--hide", "docs/private")
        self.assertEqual(code, 2)
        self.assertIn("not a path", message)
