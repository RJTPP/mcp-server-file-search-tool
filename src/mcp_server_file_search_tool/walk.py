"""Walking folders within a time and size budget, and matching names with globs."""

import os
import re
import stat
import time
import unicodedata
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import regex

from .paths import (
    FileToolError,
    Root,
    Rules,
    Target,
    blocked_reason,
    display_path,
    fold,
    inside,
    is_app_data,
    is_hidden,
    is_secret,
    is_system_path,
    name_matches,
)

MAX_WALK_ENTRIES = 100_000
MAX_PATTERN_CHARS = 300

# Left out while walking because they are noise, not secrets.
NOISE_DIR_NAMES = frozenset({
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache",
    ".pytest_cache", ".ruff_cache", ".tox", ".next", ".nuxt", ".cache", "dist", "build", "target",
})  # fmt: skip


class Budget:
    """Limits how long one call may run and how many entries it may visit."""

    def __init__(self, seconds: float):
        self.deadline = time.monotonic() + seconds
        self.entries = 0
        self.timed_out = False
        self.too_many = False

    def spend(self) -> bool:
        """Counts one entry. False once the budget is used up."""
        self.entries += 1
        if self.entries > MAX_WALK_ENTRIES:
            self.too_many = True
        return not self.too_many and self.check_time()

    def check_time(self) -> bool:
        if time.monotonic() >= self.deadline:
            self.timed_out = True
        return not self.timed_out

    def remaining(self) -> float:
        return max(0.0, self.deadline - time.monotonic())

    @property
    def spent(self) -> bool:
        return self.timed_out or self.too_many

    def note(self) -> str:
        if self.timed_out:
            return "The time limit was reached, so the results are incomplete. Use a smaller folder."
        if self.too_many:
            return f"The limit of {MAX_WALK_ENTRIES:,} entries was reached, so the results are incomplete. Use a smaller folder."
        return ""


@dataclass
class Skipped:
    """Counts of what a walk left out, so the answer can say so."""

    hidden: int = 0
    ignored: int = 0
    blocked: int = 0
    unreadable: int = 0
    outside: int = 0

    def note(self) -> str:
        bits = [
            f"{count} {what}"
            for count, what in (
                (self.hidden, "hidden"),
                (self.ignored, "ignored (such as .git or node_modules)"),
                (self.blocked, "blocked for safety"),
                (self.outside, "link(s) to outside the folder"),
                (self.unreadable, "unreadable"),
            )
            if count
        ]
        return f"Skipped: {', '.join(bits)}." if bits else ""


@dataclass(frozen=True, slots=True)
class Entry:
    root: Root
    real: Path
    rel_parts: tuple[str, ...]
    is_dir: bool
    is_link: bool
    size: int
    mtime: float

    @property
    def name(self) -> str:
        return self.rel_parts[-1] if self.rel_parts else self.root.name

    @property
    def display(self) -> str:
        return display_path(self.root, self.rel_parts)


def walk(start: Target, max_depth: int | None, budget: Budget, skipped: Skipped, rules: Rules) -> Iterator[Entry]:
    """
    Yields what is below a folder, level by level, sorted by name in each folder.
    Linked folders are never entered. Linked files count only when the real file is
    inside the same shared folder and is not blocked.
    """
    queue = deque([(start.real, start.rel_parts, 1)])
    while queue:
        folder, rel_parts, depth = queue.popleft()
        try:
            with os.scandir(folder) as found:
                items = sorted(found, key=lambda item: (fold(item.name), item.name))
        except OSError:
            skipped.unreadable += 1
            continue
        for item in items:
            if not budget.spend():
                return
            entry = _check_item(item, start.root, rel_parts, skipped, rules)
            if entry is None:
                continue
            yield entry
            if entry.is_dir and not entry.is_link and (max_depth is None or depth < max_depth):
                queue.append((entry.real, entry.rel_parts, depth + 1))


def _check_item(item: os.DirEntry, root: Root, rel_parts, skipped: Skipped, rules: Rules) -> Entry | None:
    name = item.name
    if is_secret(name, rules):
        skipped.blocked += 1
        return None
    if not rules.show_hidden and is_hidden(name):
        skipped.hidden += 1
        return None
    if name_matches(name, rules.skip):
        skipped.ignored += 1
        return None
    real = Path(item.path)
    try:
        is_link = item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction())  # 3.12+
        if is_link:
            real = real.resolve(strict=True)
            if not inside(real, root.real):
                skipped.outside += 1
                return None
            if blocked_reason(real, real.relative_to(root.real).parts, root, rules):
                skipped.blocked += 1
                return None
        info = real.stat() if is_link else item.stat(follow_symlinks=False)
    except (OSError, RuntimeError):
        skipped.unreadable += 1
        return None
    is_dir = stat.S_ISDIR(info.st_mode)
    if is_dir:
        if fold(name) in NOISE_DIR_NAMES:
            skipped.ignored += 1
            return None
        if is_system_path(real) or is_app_data(real, root):
            skipped.blocked += 1
            return None
    elif not stat.S_ISREG(info.st_mode):
        return None
    return Entry(root, real, (*rel_parts, name), is_dir, is_link, 0 if is_dir else info.st_size, info.st_mtime)


# ---- Globs ------------------------------------------------------------------------------


def glob_to_regex(pattern: str) -> regex.Pattern[str]:
    """`*` and `?` stay inside one path part, `**` spans folders, `[...]` is a character set."""
    out: list[str] = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
            continue
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
            continue
        if c == "*":
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[" and (end := pattern.find("]", i + (3 if pattern[i + 1 : i + 2] in ("!", "^") else 2))) > 0:
            body = pattern[i + 1 : end]
            negate = body[0] in "!^"
            body = re.sub(r"([\\\[\]&~|])", r"\\\1", body[1:] if negate else body)
            out.append(f"(?!/)[{'^' if negate else ''}{body}]")
            i = end
        else:
            out.append(re.escape(c))
        i += 1
    try:
        return regex.compile("".join(out), regex.IGNORECASE | regex.DOTALL)
    except regex.error:
        raise FileToolError(f'The pattern "{pattern}" is not valid. Example: "*.md".') from None


class Matcher:
    """Matches a name, or the path when the glob contains '/'."""

    def __init__(self, pattern: str):
        pattern = unicodedata.normalize("NFC", (pattern or "").strip())
        if not pattern:
            raise FileToolError('The pattern is empty. Example: "*.md".')
        if len(pattern) > MAX_PATTERN_CHARS or pattern.count("*") > 12:
            raise FileToolError(f"The pattern is too long (at most {MAX_PATTERN_CHARS} characters and 12 `*`).")
        self.by_path = "/" in pattern.strip("/")
        self.regex = glob_to_regex(pattern.strip("/"))

    def matches(self, entry: Entry, start: Target) -> bool:
        if not self.by_path:
            return self._full(entry.name)
        below = "/".join(entry.rel_parts[len(start.rel_parts) :])
        return self._full(below) or self._full("/".join((entry.root.name, *entry.rel_parts)))

    def _full(self, text: str) -> bool:
        try:
            return self.regex.fullmatch(unicodedata.normalize("NFC", text), timeout=1) is not None
        except TimeoutError:
            raise FileToolError("The pattern is too slow to match. Use fewer `*`.") from None
