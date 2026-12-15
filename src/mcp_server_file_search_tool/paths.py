"""
Allowed folders and path checks. Everything that decides whether a file may be
opened is in this module.

- Only the folders given at startup are reachable. Every path is resolved to its
  real location, which must be inside its folder. Folder names are compared
  whole, never as a string prefix.
- Secrets (.env, keys, .ssh/ ...) are blocked in every command, always.
- Hidden names (starting with '.') are blocked unless --show-hidden is set.
- Only regular files are opened, and the check is repeated after opening.
"""

import fnmatch
import functools
import os
import re
import stat
import sys
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import BinaryIO

# Always blocked, matched without regard to case against every part of a path.
SECRET_FILE_PATTERNS = (
    # Settings with passwords in them
    ".env*", "*.env", "secrets.json", "secrets.y*ml", "secrets.toml", "*.secret", "*.secrets",
    ".netrc", "_netrc", ".pgpass", ".git-credentials", ".htpasswd", ".npmrc", ".pypirc", ".vault-token",
    "kubeconfig", "*.kubeconfig", "*.tfstate", "*.tfstate.*", ".*_history",
    # Keys and certificates, and copies of them such as server.key.old
    "*.key", "*.key.*", "*.pem", "*.pem.*", "*.p8", "*.p12", "*.pfx", "*.jks", "*.keystore", "*.ppk", "*.gpg",
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*",
    # Saved logins
    "credentials", "credentials.json", "credentials.csv", "credentials.y*ml", "credentials.toml", "credentials.ini",
    "credentials.db", "application_default_credentials.json", "auth.json", "token.json", "*.token",
    "client_secret*.json", "service-account*.json", "service_account*.json",
    "*.kdbx", "*.keychain", "*.keychain-db", "logins.json", "key3.db", "key4.db", "login data", "cookies.sqlite",
)  # fmt: skip
SECRET_DIR_NAMES = frozenset({
    ".ssh", ".gnupg", ".aws", ".azure", ".gcloud", ".gcp", ".kube", ".docker", ".password-store",
    "secrets", ".secrets",
})  # fmt: skip

# These hold devices and process details (such as environment variables), not documents.
SYSTEM_DIRS = ("/proc", "/sys", "/dev")

# Formatting characters that can make a name look like another one.
_DIRECTION_MARKS = frozenset("\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


class FileToolError(Exception):
    """A problem the model can fix by changing its call. The message is shown to the model."""


@dataclass(frozen=True)
class Rules:
    """What is blocked or skipped, on top of the built-in lists."""

    show_hidden: bool = False
    hide: tuple[str, ...] = ()  # blocked completely, like secrets
    skip: tuple[str, ...] = ()  # left out of listings and searches, but can be opened directly


@dataclass(frozen=True)
class Root:
    name: str
    real: Path


@dataclass(frozen=True)
class Target:
    """A checked path inside an allowed folder."""

    root: Root
    real: Path
    rel_parts: tuple[str, ...] = field(default=())

    @property
    def display(self) -> str:
        return display_path(self.root, self.rel_parts)


def printable(name: str) -> str:
    """Keeps a file name on one line and readable, whatever characters it contains."""
    if name.isprintable():
        return name
    return "".join("\N{REPLACEMENT CHARACTER}" if _is_unsafe(c) else c for c in name)


def _is_unsafe(c: str) -> bool:
    return unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") or c in _DIRECTION_MARKS


def display_path(root: Root, rel_parts: Iterable[str]) -> str:
    return "/".join(printable(p) for p in (root.name, *rel_parts))


def fold(name: str) -> str:
    """A form for comparing names that ignores case, accent encoding and invisible characters."""
    if name.isascii():
        return name.lower()
    visible = "".join(c for c in unicodedata.normalize("NFC", name) if unicodedata.category(c) != "Cf")
    return unicodedata.normalize("NFC", visible.casefold())


def name_matches(name: str, patterns: Iterable[str]) -> bool:
    folded = fold(name)
    return any(fnmatch.fnmatchcase(folded, fold(p)) for p in patterns)


_SECRET_FILE_REGEX = re.compile("|".join(fnmatch.translate(p) for p in SECRET_FILE_PATTERNS))


def is_secret(name: str, rules: Rules) -> bool:
    folded = fold(name)
    return folded in SECRET_DIR_NAMES or bool(_SECRET_FILE_REGEX.match(folded)) or name_matches(name, rules.hide)


def is_hidden(name: str) -> bool:
    return fold(name).startswith(".")


def inside(path: Path, folder: Path) -> bool:
    return path == folder or path.is_relative_to(folder)


def inside_any_case(path: Path, folder: Path) -> bool:
    """Like inside(), for blocking: macOS and Windows open the same folder under any letter case."""
    wanted = [fold(p) for p in folder.parts]
    return [fold(p) for p in path.parts[: len(wanted)]] == wanted


def is_system_path(real: Path) -> bool:
    return os.name != "nt" and any(inside_any_case(real, Path(d)) for d in SYSTEM_DIRS)


def is_too_broad(real: Path) -> bool:
    """True for a whole disk, and for folders such as /Users that hold everyone's files."""
    if real == Path(real.anchor) or (sys.platform == "darwin" and inside_any_case(real, Path("/System"))):
        return True
    home = home_dir()
    return fold(str(real)) in ("/volumes", "/users", "/home") or (
        home is not None and inside_any_case(home, real) and len(real.parts) < len(home.parts)
    )


@functools.cache
def home_dir() -> Path | None:
    try:
        return Path.home().resolve()
    except (OSError, RuntimeError):
        return None


def app_data_dirs() -> tuple[Path, ...]:
    """Where apps keep browser profiles, mail and saved logins inside the home folder."""
    home = home_dir()
    return (home / "Library", home / "AppData") if home else ()


def is_app_data(real: Path, root: Root) -> bool:
    """True for app data inside a shared home folder, unless that folder itself was shared."""
    return any(inside_any_case(real, d) and not inside_any_case(root.real, d) for d in app_data_dirs())


def blocked_reason(real: Path, rel_parts: Sequence[str], root: Root, rules: Rules) -> str:
    """Why a path may not be opened, or an empty string when it may."""
    if any(is_secret(p, rules) for p in rel_parts):
        return "it is blocked by the safety rules because it looks like a secret or key"
    if not rules.show_hidden and any(is_hidden(p) for p in rel_parts):
        return "it is hidden (a name starting with '.'). The user can allow hidden files with --show-hidden"
    if is_system_path(real):
        return "it is in a system folder"
    if is_app_data(real, root):
        return "it is in the folder where apps keep private data"
    return ""


# ---- Allowed folders ----------------------------------------------------------------


def parse_roots(specs: Iterable[str]) -> tuple[list[Root], list[str]]:
    """
    Reads the folders given at startup, each as `/path` or `name=/path`.
    Returns the usable folders and a list of problems.
    """
    roots: list[Root] = []
    problems: list[str] = []
    for spec in specs:
        name, raw = "", spec.strip()
        before, equals, after = raw.partition("=")
        if equals and not re.search(r"[/\\]", before) and not Path(raw).expanduser().is_dir():
            name, raw = before.strip(), after.strip()
        label = printable(name or Path(raw).name or raw or "(empty)")
        if not raw:
            problems.append(f"'{label}' has no path")
            continue
        try:
            real = Path(raw).expanduser().resolve(strict=True)
            usable = real.is_dir()
        except (OSError, RuntimeError, ValueError):
            usable = False
        if not usable:
            problems.append(f"'{label}' is missing or is not a folder")
            continue
        if is_too_broad(real):
            problems.append(f"'{label}' is a whole disk or holds every user's files; share specific folders instead")
            continue
        if is_system_path(real):
            problems.append(f"'{label}' is a system folder")
            continue
        if any(r.real.samefile(real) for r in roots):
            continue
        roots.append(Root(_unique_name(name or real.name, roots), real))
    return roots, problems


def _unique_name(wanted: str, roots: list[Root]) -> str:
    base = re.sub(r"[^\w.\- ]+", "_", unicodedata.normalize("NFC", wanted)).strip(" .") or "folder"
    used = {fold(r.name) for r in roots}
    name, n = base, 2
    while fold(name) in used:
        name, n = f"{base}-{n}", n + 1
    return name


# ---- Resolving a path from the model ---------------------------------------------------


def resolve_path(roots: Sequence[Root], path: str, rules: Rules) -> Target | None:
    """
    Turns a path from the model into a checked Target, or None for the top level.
    Raises FileToolError when the path is not allowed.
    """
    text = path or ""
    if "\x00" in text:
        raise FileToolError("The path contains a null byte.")
    if os.name == "nt":
        text = text.replace("\\", "/")
    if not text.strip().strip("./"):
        if ".." in text:
            raise FileToolError("'..' is not allowed in paths. Start the path with the name of a shared folder.")
        return None

    root, rest = _split_root(roots, text)
    if os.name == "nt" and any(":" in p or p != p.rstrip(". ") for p in rest):
        raise FileToolError("That form of path is not supported.")
    _refuse_blocked(root.real.joinpath(*rest), rest, root, rules, text)

    real = _resolve_existing(root, rest, text)
    rel_parts = real.relative_to(root.real).parts
    _refuse_blocked(real, rel_parts, root, rules, text)
    return Target(root, real, rel_parts)


def _split_root(roots: Sequence[Root], text: str) -> tuple[Root, tuple[str, ...]]:
    names = ", ".join(r.name for r in roots)
    if text.lstrip().startswith("~") or Path(text.lstrip()).is_absolute():
        # A full path is accepted when it is inside a shared folder. Deepest folder first.
        try:
            full = Path(text.lstrip()).expanduser().resolve(strict=False)
        except (OSError, RuntimeError, ValueError):
            full = None
        for root in sorted(roots, key=lambda r: len(r.real.parts), reverse=True):
            if full is not None and inside(full, root.real):
                return root, full.relative_to(root.real).parts
        raise FileToolError(f"'{text}' is outside the shared folders. Start the path with one of: {names}.")

    parts = [p for p in PurePosixPath(text).parts if p != "."]
    if ".." in parts:
        raise FileToolError("'..' is not allowed in paths. Start the path with the name of a shared folder.")
    for root in roots:
        if fold(root.name) == fold(parts[0].strip()):
            return root, tuple(parts[1:])
    raise FileToolError(
        f"'{parts[0].strip()}' is not a shared folder. Start the path with one of: {names}. "
        f'Example: files_list(path="{roots[0].name}").'
    )


def _resolve_existing(root: Root, rest: tuple[str, ...], text: str) -> Path:
    # Accented names can be stored in two encodings, and a name can really end in a space.
    attempts = [rest]
    for form in ("NFC", "NFD"):
        attempts.append(tuple(unicodedata.normalize(form, p) for p in rest))
    if rest:
        attempts += [(*a[:-1], a[-1].rstrip()) for a in attempts if a[-1].strip()]
    for attempt in dict.fromkeys(attempts):
        try:
            path = root.real.joinpath(*attempt)
            # Checked first, so that the answer never tells what exists outside.
            if not inside(path.resolve(strict=False), root.real):
                raise FileToolError(f"'{text}' is a link to somewhere outside the shared folder '{root.name}'.")
            real = path.resolve(strict=True)
            if not inside(real, root.real):
                raise FileToolError(f"'{text}' is a link to somewhere outside the shared folder '{root.name}'.")
            return real
        except (FileNotFoundError, NotADirectoryError):
            continue
        except (OSError, RuntimeError, ValueError):
            raise FileToolError(f"'{text}' cannot be opened (a broken link or no permission).") from None
    raise FileToolError(f"'{text}' does not exist. Use files_list or files_find to see what is there.")


def _refuse_blocked(real: Path, rel_parts: Sequence[str], root: Root, rules: Rules, text: str) -> None:
    reason = blocked_reason(real, rel_parts, root, rules)
    if reason:
        raise FileToolError(f"'{text}' cannot be opened: {reason}.")


# ---- Opening files ------------------------------------------------------------------------


def open_regular_file(real: Path) -> tuple[BinaryIO, os.stat_result]:
    """
    Opens an already checked path for reading, only if it is a regular file and
    still the one that was checked (it could have been swapped for a link).
    """
    try:
        before = os.stat(real, follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode):
            raise FileToolError("That path is not a regular file.")
        flags = os.O_RDONLY
        for name in ("O_NOFOLLOW", "O_NONBLOCK", "O_BINARY", "O_CLOEXEC"):
            flags |= getattr(os, name, 0)
        fd = os.open(real, flags)
    except OSError as err:
        raise FileToolError(f"The file cannot be opened ({err.strerror or 'unknown error'}).") from None
    try:
        after = os.fstat(fd)
        same = (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
        if not stat.S_ISREG(after.st_mode) or not same or real.resolve(strict=True) != real:
            raise FileToolError("The file changed while it was being opened. Try again.")
        return os.fdopen(fd, "rb"), after
    except OSError:
        os.close(fd)
        raise FileToolError("The file changed while it was being opened. Try again.") from None
    except BaseException:
        os.close(fd)
        raise
