"""Builds a folder with every kind of file the tests need."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from mcp_server_file_search_tool.paths import Rules, parse_roots
from mcp_server_file_search_tool.tools import FileTools, Settings


def write(path: Path, content: str | bytes = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode() if isinstance(content, str) else content)
    return path


def make_pdf(path: Path, pages: list[list[str]]) -> Path:
    """A small PDF with one text line per string."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "", "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for lines in pages:
        text = " ".join(f"({line}) Tj T*" for line in lines)
        stream = f"BT /F1 12 Tf 14 TL 50 750 Td {text} ET"
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {len(objects)} 0 R "
            "/Resources << /Font << /F1 3 0 R >> >> >>"
        )
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    data, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(data))
        data += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    start = len(data)
    data += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    data += "".join(f"{offset:010} 00000 n \n" for offset in offsets).encode()
    data += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode()
    return write(path, data)


class FolderCase(unittest.TestCase):
    """
    base/
      docs/                 shared as "docs"
        readme.md, guide/intro.md, guide/deep/notes.txt, image.bin
        .env, keys/id_rsa, .ssh/config     secrets
        .hidden.md                         hidden
        node_modules/pkg/index.js          ignored
        link_out, link_dir                 links to ../outside
        link_in -> readme.md, loop -> loop
      docs_private/         same beginning of the name, not shared
      outside/
      other/                shared as "other"
    """

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="file-search-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.docs = docs = self.base / "docs"
        write(docs / "readme.md", "# Readme\nHello world\nTODO: write more\n")
        write(docs / "guide/intro.md", "Intro line\nhello again\n")
        write(docs / "guide/deep/notes.txt", "deep notes\nTODO deep\n")
        write(docs / "image.bin", b"\x89PNG\x00\x00TODO")
        write(docs / ".env", "API_KEY=supersecret\n")
        write(docs / "keys/id_rsa", "PRIVATE KEY\n")
        write(docs / ".ssh/config", "Host secrethost\n")
        write(docs / ".hidden.md", "hidden TODO\n")
        write(docs / "node_modules/pkg/index.js", "TODO in deps\n")
        write(self.base / "docs_private/private.txt", "sibling content\n")
        write(self.base / "outside/outside.txt", "outside content\n")
        write(self.base / "other/data.csv", "a,b\n1,2\n")
        os.symlink(self.base / "outside/outside.txt", docs / "link_out")
        os.symlink(self.base / "outside", docs / "link_dir")
        os.symlink(docs / "readme.md", docs / "link_in")
        os.symlink(docs / "loop", docs / "loop")
        self.files = self.tools()

    def tools(self, folders=None, show_hidden=False, hide=(), skip=(), **settings) -> FileTools:
        roots, problems = parse_roots(folders or [str(self.docs), str(self.base / "other")])
        return FileTools(
            Settings(tuple(roots), tuple(problems), Rules(show_hidden, tuple(hide), tuple(skip)), **settings)
        )
