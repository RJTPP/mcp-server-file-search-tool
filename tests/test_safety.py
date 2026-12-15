"""What must never be reachable, whatever the model asks for."""

import os
import sys
import unittest
from unittest import mock

from mcp_server_file_search_tool import paths
from mcp_server_file_search_tool.paths import FileToolError, Rules, is_secret, parse_roots

from .helpers import FolderCase, write

LEAKS = ("supersecret", "PRIVATE KEY", "secrethost", "sibling content", "outside content")


class SafetyCase(FolderCase):
    def refused(self, path, text="", files=None):
        with self.assertRaises(FileToolError) as caught:
            (files or self.files).read_file(path)
        message = str(caught.exception)
        self.assertIn(text, message)
        for leak in LEAKS:
            self.assertNotIn(leak, message)
        return message


class Escapes(SafetyCase):
    def test_parent_folder(self):
        self.refused("docs/../outside/outside.txt", "'..' is not allowed")
        self.refused("../outside/outside.txt", "'..' is not allowed")

    def test_full_paths(self):
        self.refused(str(self.base / "docs_private/private.txt"), "outside the shared folders")
        self.refused("/etc/hosts", "outside the shared folders")
        self.refused("~/anything.txt", "outside the shared folders")
        self.assertIn("Hello world", self.files.read_file(str(self.docs / "readme.md")))

    def test_links_that_leave_the_folder(self):
        self.refused("docs/link_out", "outside the shared folder")
        self.refused("docs/link_dir/outside.txt", "outside the shared folder")
        with self.assertRaises(FileToolError):
            self.files.list_folder("docs/link_dir")

    def test_links_do_not_tell_what_exists_outside(self):
        there = self.refused("docs/link_dir/outside.txt")
        missing = self.refused("docs/link_dir/missing.txt")
        self.assertEqual(there.replace("outside.txt", ""), missing.replace("missing.txt", ""))

    def test_broken_inputs(self):
        self.refused("docs/loop")
        self.refused("docs/readme.md\x00.txt", "null byte")
        self.refused("docs/readme.md/x", "does not exist")
        self.refused("docs/" + "x" * 5000)

    def test_walks_stay_inside(self):
        for out in (
            self.files.find_files("*"),
            self.files.search_files("content"),
            self.files.list_folder("docs", 5),
        ):
            for leak in (*LEAKS, "link_dir", "link_out", "docs_private"):
                self.assertNotIn(leak, out)

    def test_full_location_is_not_shown(self):
        for out in (
            self.files.list_folder(),
            self.files.list_folder("docs", 5),
            self.files.find_files("*"),
            self.files.search_files("todo"),
            self.files.read_file("docs/readme.md"),
            self.refused("docs/nope.txt"),
            self.refused("docs/link_out"),
        ):
            self.assertNotIn(str(self.base), out)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs pipes")
    def test_pipes_are_not_opened(self):
        os.mkfifo(self.docs / "pipe")
        self.refused("docs/pipe", "not a regular file")
        self.assertNotIn("pipe", self.files.find_files("*"))

    def test_file_swapped_for_a_link_after_the_check(self):
        target = write(self.docs / "swap.txt", "safe\n")
        real_stat, swapped = os.stat, []

        def swap(path, *args, **kwargs):
            info = real_stat(path, *args, **kwargs)
            if str(path) == str(target) and not swapped:
                swapped.append(True)
                target.unlink()
                os.symlink(self.base / "outside/outside.txt", target)
            return info

        with mock.patch.object(paths.os, "stat", swap), self.assertRaises(FileToolError):
            paths.open_regular_file(target)

    def test_folder_swapped_for_a_link_after_the_check(self):
        target = write(self.docs / "box/outside.txt", "safe\n")
        (self.docs / "box").rename(self.docs / "old")
        os.symlink(self.base / "outside", self.docs / "box")
        with self.assertRaises(FileToolError):
            paths.open_regular_file(target)


class Secrets(SafetyCase):
    def test_cannot_be_read_even_with_hidden_files_on(self):
        shown = self.tools(show_hidden=True)
        for path in ("docs/.env", "docs/.ENV", "docs/keys/id_rsa", "docs/.ssh/config", "docs/.s\u200bsh/config"):
            self.refused(path, "secret or key")
            self.refused(path, "secret or key", shown)

    def test_do_not_appear_anywhere(self):
        shown = self.tools(show_hidden=True)
        os.symlink(self.docs / ".env", self.docs / "innocent.txt")
        os.symlink(self.docs / ".ssh", self.docs / "innocent")
        for out in (
            shown.list_folder("docs", 5),
            shown.find_files("*"),
            shown.search_files("e"),
            shown.search_files("KEY"),
        ):
            for leak in (*LEAKS, ".env", "id_rsa", ".ssh", "innocent"):
                self.assertNotIn(leak, out)
        self.refused("docs/innocent.txt", "secret or key")
        self.refused("docs/innocent/config", "secret or key")

    def test_names(self):
        for name in (
            ".env",
            ".env.local",
            "prod.env",
            "server.KEY",
            "id_ed25519.pub",
            "credentials",
            "vault.kdbx",
            ".aws",
        ):
            self.assertTrue(is_secret(name, Rules()), name)
        for name in (".env-prod", ".env~", ".envrc", "credentials.csv", "AuthKey_X.p8", "server.key.old", "server.pem.bak",
                     "logins.json", "Login Data", "key4.db", "kubeconfig", "terraform.tfstate", ".zsh_history"):  # fmt: skip
            self.assertTrue(is_secret(name, Rules()), name)
        for name in ("credentials-guide.md", "keynote.txt", "history.md"):
            self.assertFalse(is_secret(name, Rules()), name)
        for name in ("readme.md", "environment.md", "keyboard.txt", "monkey.py", "envelope.env.md"):
            self.assertFalse(is_secret(name, Rules()), name)

    def test_extra_names_to_hide(self):
        files = self.tools(hide=["*.csv", "Guide"])
        self.refused("other/data.csv", "blocked by the safety rules", files)
        self.refused("docs/guide/intro.md", "blocked by the safety rules", files)
        self.assertNotIn("intro", files.find_files("*"))


class Hidden(SafetyCase):
    def test_blocked_unless_allowed(self):
        # In 0.1, a file in a hidden folder could be read because only its own name was checked.
        write(self.docs / ".config/app.txt", "app settings\n")
        self.refused("docs/.hidden.md", "--show-hidden")
        self.refused("docs/.config/app.txt", "--show-hidden")
        self.assertNotIn("app.txt", self.files.find_files("*"))
        shown = self.tools(show_hidden=True)
        self.assertIn("app settings", shown.read_file("docs/.config/app.txt"))
        self.assertIn("docs/.hidden.md", shown.find_files("*.md"))

    def test_a_shared_folder_may_itself_be_hidden(self):
        write(self.base / ".notes/a.txt", "fine\n")
        self.assertIn("fine", self.tools([str(self.base / ".notes")]).read_file("notes/a.txt"))


class SharedFolders(SafetyCase):
    def test_refused_at_startup(self):
        roots, problems = parse_roots(
            ["/", "/dev", str(self.base / "nope"), str(self.docs / "readme.md"), "", str(self.docs)]
        )
        self.assertEqual([r.name for r in roots], ["docs"])
        self.assertEqual(len(problems), 5)
        self.assertNotIn(str(self.base), " ".join(problems))

    def test_too_broad(self):
        home = self.base / "Users/ann"
        write(home / "a.txt")
        with mock.patch.object(paths, "home_dir", lambda: home):
            self.assertEqual(parse_roots([str(self.base / "Users"), str(self.base)])[0], [])
            self.assertEqual(len(parse_roots([str(home)])[0]), 1)
        if sys.platform == "darwin":
            self.assertEqual(parse_roots(["/System/Volumes/Data", "/Volumes", "/Users", "/DEV"])[0], [])

    def test_problems_do_not_show_the_location(self):
        _, problems = parse_roots([str(self.base / "x=y/gone")])
        self.assertEqual(problems, ["'gone' is missing or is not a folder"])

    def test_names(self):
        write(self.base / "more/docs/x.txt")
        write(self.base / "a=b/x.txt")
        roots, _ = parse_roots(
            [
                str(self.docs),
                str(self.base / "more/docs"),
                f"My notes={self.base / 'other'}",
                str(self.base / "a=b"),
                str(self.docs),
            ]
        )
        self.assertEqual([r.name for r in roots], ["docs", "docs-2", "My notes", "a_b"])

    def test_system_folders_inside_a_shared_folder(self):
        with mock.patch.object(paths, "SYSTEM_DIRS", (str(self.docs / "guide"),)):
            self.refused("docs/guide/intro.md", "system folder")
            self.assertNotIn("intro", self.files.find_files("*"))

    def test_app_data_in_a_shared_home_folder(self):
        write(self.docs / "Library/Cookies.txt", "cookie\n")
        with mock.patch.object(paths, "app_data_dirs", lambda: (self.docs / "Library",)):
            self.refused("docs/Library/Cookies.txt", "private data")
            self.assertNotIn("Cookies", self.files.find_files("*"))
            self.assertNotIn("Library", self.files.list_folder("docs"))
            if (self.docs / "LIBRARY").exists():  # a disk that ignores letter case
                self.refused("docs/library/cookies.txt", "private data")
                with self.assertRaises(FileToolError):
                    self.files.list_folder("docs/LIBRARY")
            itself = self.tools([str(self.docs / "Library")])
            self.assertIn("cookie", itself.read_file("Library/Cookies.txt"))

    @unittest.skipUnless(sys.platform == "darwin", "macOS names")
    def test_app_data_is_the_mac_library_folder(self):
        self.assertIn(paths.Path.home() / "Library", paths.app_data_dirs())
