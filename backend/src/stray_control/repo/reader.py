"""Read desired state from an iructl repository.

This adapter is the only place that touches iructl's repository internals (pinned ~=1.3),
so an upstream refactor is contained here.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from iructl.repository import CustomApp, CustomProfile, CustomScript, MemberBase, Repository

from ..config import ResourceType

MEMBER_TYPES: dict[ResourceType, type[MemberBase]] = {
    ResourceType.PROFILE: CustomProfile,
    ResourceType.SCRIPT: CustomScript,
    ResourceType.APP: CustomApp,
}
ROOT_MARKER = ".iructl"


class RepoError(RuntimeError):
    pass


@dataclass
class RepoSnapshot:
    root: Path
    commit: str | None
    dirty: bool
    members: dict[ResourceType, dict[str, MemberBase]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


def git_env() -> dict[str, str]:
    """Environment for every git call: never prompt, never take optional locks, only https/ssh transports."""
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "GIT_ALLOW_PROTOCOL": "https:ssh"}


# A repo's own .git/config can name commands that git runs for read-only commands (core.fsmonitor); a checkout we
# did not create must not be able to do that.
_SAFE_GIT = ["-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "core.pager=cat"]


def _git(root: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", *_SAFE_GIT, "-C", str(root), *args],
            capture_output=True, text=True, timeout=30, check=True, env=git_env(),
        )  # fmt: skip
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip()


def git_state(root: Path) -> tuple[str | None, bool]:
    """Return (HEAD commit, working tree dirty) or (None, False) outside git."""
    commit = _git(root, "rev-parse", "HEAD")
    if commit is None:
        return None, False
    status = _git(root, "status", "--porcelain", "--untracked-files=normal", "--", ".")
    return commit, bool(status)


def unsafe_links(base: Path, root: Path) -> list[str]:
    """Symlinks under ``base`` whose target is outside ``root`` (the repo), and non-regular files.

    iructl follows symlinks when it reads a member, so a link such as ``script.zsh -> ~/.ssh/id_ed25519``
    in a repo would put that file's text into scan results, the database and the UI.
    """
    root = root.resolve()
    found: list[str] = []
    for current, dirs, files in os.walk(base, followlinks=False):
        for name in [*dirs, *files]:
            path = Path(current, name)
            rel = path.relative_to(base.parent).as_posix()
            if path.is_symlink():
                if not path.resolve().is_relative_to(root):
                    found.append(f"{rel} is a symlink to outside the repository")
            elif not (path.is_dir() or path.is_file()):
                found.append(f"{rel} is not a regular file")
    return found


class RepoReader:
    def __init__(self, root: Path) -> None:
        self.root = root.expanduser().resolve()
        if not (self.root / ROOT_MARKER).is_file():
            raise RepoError(f"{self.root} is not an iructl repository (missing {ROOT_MARKER})")

    def snapshot(self, resources: list[ResourceType]) -> RepoSnapshot:
        commit, dirty = git_state(self.root)
        snap = RepoSnapshot(root=self.root, commit=commit, dirty=dirty)
        for rtype in resources:
            model = MEMBER_TYPES[rtype]
            subdir = self.root / model.directory_name
            if not subdir.is_dir():
                snap.members[rtype] = {}
                continue
            if problems := unsafe_links(subdir, self.root):
                shown = "; ".join(problems[:5]) + (f" (+{len(problems) - 5} more)" if len(problems) > 5 else "")
                snap.errors.append(f"{rtype}: refusing to read: {shown}")
                continue
            try:
                repo = Repository.load_path(model=model, path=subdir)
            except Exception as error:  # iructl raises a family of repository errors
                snap.errors.append(f"{rtype}: {error}")
                continue
            snap.members[rtype] = {member_id: repo[member_id] for member_id in repo}
        return snap
