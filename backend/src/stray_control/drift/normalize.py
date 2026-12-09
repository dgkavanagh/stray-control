"""Turn live payloads into iructl members and compute field-level differences.

Equality is iructl's own ``diff_hash`` so "in sync" here means exactly what iructl means
after a push. When the hashes differ, the field diff explains *why*; if every difference is
cosmetic (plist formatting, line endings) the item is reported in sync with a note.
"""

from __future__ import annotations

import difflib
import plistlib
from collections.abc import Iterable
from typing import Any
from xml.parsers import expat

from deepdiff import DeepDiff
from iructl.repository import MemberBase, Mobileconfig, Script

from .models import FieldDiff


def member_from_payload(model: type[MemberBase], payload: Any) -> MemberBase:
    return model.from_api_payload(payload)


def _info_value(member: MemberBase, key: str) -> Any:
    # InfoFile._hash_value resolves dotted keys such as "file.sha256" exactly as diff_hash does.
    return member.info._hash_value(key)  # noqa: SLF001 - intentional reuse of iructl hashing semantics


MAX_DIFF_CHARS = 200_000  # stored and shown per content field; the rest is replaced by a one-line notice


def unified(repo_text: str, live_text: str, name: str) -> str:
    lines = difflib.unified_diff(
        repo_text.splitlines(keepends=True),
        live_text.splitlines(keepends=True),
        fromfile=f"repo/{name}",
        tofile=f"live/{name}",
    )
    text = "".join(lines)
    if len(text) > MAX_DIFF_CHARS:
        # A line starting with a backslash is ignored by diff parsers (like "\\ No newline at end of file").
        text = (
            text[:MAX_DIFF_CHARS] + f"\n\\ diff truncated: {len(text) - MAX_DIFF_CHARS:,} more characters not shown\n"
        )
    return text


def _parse_plist(text: str) -> dict[str, Any] | None:
    try:
        return plistlib.loads(text.encode("utf-8"))
    except (plistlib.InvalidFileException, expat.ExpatError, ValueError):
        return None


def _drop_paths(data: Any, ignore: Iterable[str]) -> Any:
    """Remove ignored keys anywhere in a plist tree (match by key name)."""
    ignore = set(ignore)
    if not ignore:
        return data
    if isinstance(data, dict):
        return {k: _drop_paths(v, ignore) for k, v in data.items() if k not in ignore}
    if isinstance(data, list):
        return [_drop_paths(v, ignore) for v in data]
    return data


def _normalize_script(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").strip().split("\n"))


def content_diff(name: str, repo_child: Any, live_child: Any, plist_ignore: Iterable[str] = ()) -> FieldDiff | None:
    """Diff one content child. Returns None when equal or only cosmetically different."""
    repo_text = repo_child.content if repo_child is not None else ""
    live_text = live_child.content if live_child is not None else ""
    if repo_text == live_text:
        return None

    cls = type(repo_child or live_child)
    if issubclass(cls, Mobileconfig):
        repo_data, live_data = _parse_plist(repo_text), _parse_plist(live_text)
        if repo_data is not None and live_data is not None:
            dd = DeepDiff(_drop_paths(repo_data, plist_ignore), _drop_paths(live_data, plist_ignore), verbose_level=2)
            if not dd:
                return None
            changes = []
            for change_type, entries in dd.to_dict().items():
                paths = entries if isinstance(entries, (list, set)) else entries.keys()
                for path in paths:
                    changes.append(f"{change_type.replace('_', ' ')}: {str(path).replace('root', '', 1)}")
            return FieldDiff(
                kind="content", path=name, changes=sorted(changes), text_diff=unified(repo_text, live_text, name)
            )
    elif issubclass(cls, Script) and _normalize_script(repo_text) == _normalize_script(live_text):
        return None

    return FieldDiff(
        kind="content",
        path=name,
        changes=["content differs"]
        if repo_child and live_child
        else ["missing in live" if repo_child else "missing in repo"],
        text_diff=unified(repo_text, live_text, name),
    )


def member_diffs(repo: MemberBase, live: MemberBase, plist_ignore: Iterable[str] = ()) -> list[FieldDiff]:
    """Field-level differences between a repo member and a live member (repo is truth)."""
    diffs: list[FieldDiff] = []
    for key in type(repo.info).HASH_KEYS:
        repo_value, live_value = _info_value(repo, key), _info_value(live, key)
        if key.startswith("runs_on_"):
            repo_value, live_value = bool(repo_value), bool(live_value)
        if repo_value != live_value:
            diffs.append(FieldDiff(kind="info", path=key, repo=repo_value, live=live_value, changes=["value differs"]))
    for spec in repo._config.content_specs:  # noqa: SLF001
        diff = content_diff(spec.attribute, getattr(repo, spec.attribute), getattr(live, spec.attribute), plist_ignore)
        if diff is not None:
            diffs.append(diff)
    return diffs
