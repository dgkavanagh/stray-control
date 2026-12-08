"""Read desired state from an iructl repository.

This adapter is the only place that touches iructl's repository internals (pinned ~=1.3),
so an upstream refactor is contained here.
"""

from __future__ import annotations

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


def _git(root: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=30, check=True)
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
            try:
                repo = Repository.load_path(model=model, path=subdir)
            except Exception as error:  # iructl raises a family of repository errors
                snap.errors.append(f"{rtype}: {error}")
                continue
            snap.members[rtype] = {member_id: repo[member_id] for member_id in repo}
        return snap
