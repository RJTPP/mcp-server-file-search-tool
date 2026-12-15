"""The start command: reads the shared folders and options, then serves over stdio."""

import argparse
import contextlib
import sys
from collections.abc import Sequence

from . import __version__
from .paths import Rules, parse_roots
from .tools import Settings

NAME = "mcp-server-file-search-tool"


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=NAME,
        description="Read-only MCP server that lets an AI app list, find, search and read files in the folders you choose.",
    )
    p.add_argument("folders", nargs="+", metavar="FOLDER", help="a folder to share, as /path or name=/path")
    p.add_argument("--show-hidden", action="store_true", help="allow names starting with '.' (secrets stay blocked)")
    p.add_argument(
        "--hide",
        type=_name,
        action="append",
        default=[],
        metavar="NAME",
        help="block files or folders with this name, such as '*.sqlite' (repeatable)",
    )
    p.add_argument(
        "--skip",
        type=_name,
        action="append",
        default=[],
        metavar="NAME",
        help="leave this name out of listings and searches (repeatable)",
    )
    p.add_argument(
        "--max-output",
        type=_number(2_000, 1_000_000),
        default=30_000,
        metavar="CHARS",
        help="most characters of results in one answer (default: 30000)",
    )
    p.add_argument(
        "--time-limit",
        type=_number(1, 600),
        default=15,
        metavar="SECONDS",
        help="most seconds one request may take (default: 15)",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def _name(text: str) -> str:
    name = text.strip().rstrip("/\\")
    if not name or "/" in name or "\\" in name:
        raise argparse.ArgumentTypeError("must be one file or folder name, not a path")
    return name


def _number(low: int, high: int):
    def number(text: str) -> int:
        value = int(text)
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"must be from {low} to {high}")
        return value

    return number


def settings_from(argv: Sequence[str] | None = None) -> Settings:
    args = parser().parse_args(argv)
    roots, problems = parse_roots(args.folders)
    for problem in problems:
        print(f"{NAME}: {problem}", file=sys.stderr)
    if not roots:
        print(f"{NAME}: none of the folders can be shared, so the server did not start", file=sys.stderr)
        raise SystemExit(2)
    rules = Rules(show_hidden=args.show_hidden, hide=tuple(args.hide), skip=tuple(args.skip))
    return Settings(tuple(roots), tuple(problems), rules, args.max_output, args.time_limit)


def main(argv: Sequence[str] | None = None) -> int:
    settings = settings_from(argv)
    from .server import build_server  # after the checks, so that --help and errors are quick

    print(f"{NAME} {__version__}: sharing {', '.join(r.name for r in settings.roots)}", file=sys.stderr)
    with contextlib.suppress(KeyboardInterrupt):
        build_server(settings).run()  # standard output belongs to the protocol from here on
    return 0
