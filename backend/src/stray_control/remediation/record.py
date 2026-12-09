"""Record the bookkeeping iructl leaves in the repo after a successful push.

After a push iructl writes the tenant's new ``updated_at`` (and a sync hash) into the item's own files. That leaves
the working tree dirty, which blocks the next push. This commits exactly that, and nothing else:

- only when the push succeeded,
- only if every changed path is inside the pushed item's folder (anything else is left alone and reported),
- with a fixed message, the user's own git identity, hooks and signing off, and never a push.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from ..repo.reader import _SAFE_GIT, git_env
from ..textsafe import sanitize

MAX_LISTED = 10
_COMMIT_FLAGS = ["-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]


def _git(root: Path, *args: str) -> tuple[bool, str]:
    try:
        done = subprocess.run(
            ["git", *_SAFE_GIT, "-C", str(root), *args],
            capture_output=True, text=True, timeout=30, env=git_env(),
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as error:
        return False, f"{type(error).__name__}: {error}"
    return done.returncode == 0, (done.stdout if done.returncode == 0 else done.stderr or done.stdout)


def changed_paths(root: Path) -> list[str] | None:
    """Repo-relative paths with uncommitted changes (tracked or untracked), or None if git cannot say."""
    ok, out = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if not ok:
        return None
    paths: list[str] = []
    entries = iter(out.split("\0"))
    for entry in entries:
        if len(entry) < 4:
            continue
        paths.append(entry[3:])
        if entry[0] in "RC":  # a rename or copy lists the source path as the next entry
            next(entries, None)
    return paths


def describe_paths(paths: list[str]) -> str:
    shown = ", ".join(sanitize(p) for p in paths[:MAX_LISTED])
    return shown + (f" (+{len(paths) - MAX_LISTED} more)" if len(paths) > MAX_LISTED else "")


def record_sync(root: Path, folder: Path, resource_type: str, item_id: str) -> str:
    """Commit the item's folder if that is all that changed. Returns one line for the audit output."""
    paths = changed_paths(root)
    if paths is None:
        return "[repository: git could not report its state, so nothing was committed]"
    if not paths:
        return ""
    prefix = folder.resolve().relative_to(root.resolve()).as_posix().rstrip("/") + "/"
    outside = [p for p in paths if not p.startswith(prefix)]
    if outside:
        where = describe_paths(paths)
        return f"[repository: files outside the pushed item changed, so nothing was committed; changed: {where}]"
    for key in ("user.name", "user.email"):
        ok, value = _git(root, "config", "--get", key)
        if not ok or not value.strip():
            return (
                f"[repository: git {key} is not set, so the sync record was not committed; "
                f"changed: {describe_paths(paths)}. Commit it yourself before the next push]"
            )
    message = f"strayctl: record iructl sync for {resource_type} {item_id}"
    ok, out = _git(root, "add", "--all", "--", folder.as_posix())
    if ok:
        ok, out = _git(root, *_COMMIT_FLAGS, "commit", "--no-verify", "-q", "-m", message, "--", folder.as_posix())
    if not ok:
        return (
            f"[repository: committing the sync record failed ({sanitize(out.strip())[:200]}); "
            f"changed: {describe_paths(paths)}. Commit it yourself before the next push]"
        )
    ok, head = _git(root, "rev-parse", "--short", "HEAD")
    return f"[repository: recorded iructl's sync of this item as commit {head.strip() if ok else '?'}]"
