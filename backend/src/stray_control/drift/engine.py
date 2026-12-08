"""Compare repo (desired) against live (actual) and produce findings."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime

from iructl.repository import MemberBase

from ..config import ResourceType
from ..live.reader import Assignment, LiveSnapshot
from ..repo.reader import MEMBER_TYPES, RepoSnapshot
from .models import Action, FieldDiff, Finding, ScanResult, Status
from .normalize import member_diffs, member_from_payload


def _rel(snapshot: RepoSnapshot, member: MemberBase) -> str | None:
    try:
        return str(member.info_path.parent.relative_to(snapshot.root))
    except (ValueError, TypeError):
        return None


def compare(
    tenant: str,
    repo: RepoSnapshot,
    live: LiveSnapshot,
    *,
    resources: Iterable[ResourceType],
    check_assignments: bool,
    plist_ignore: Iterable[str] = (),
    started_at: datetime | None = None,
) -> ScanResult:
    findings: list[Finding] = []
    errors = [*repo.errors, *live.errors]
    plist_ignore = tuple(plist_ignore)

    for rtype in resources:
        if rtype not in live.payloads or rtype not in repo.members:
            continue  # reading failed; already in errors - never report false "missing" drift
        model = MEMBER_TYPES[rtype]
        local = repo.members[rtype]
        remote = live.payloads[rtype]

        for item_id, member in local.items():
            base = dict(
                resource_type=rtype, item_id=item_id, name=member.name,
                repo_path=_rel(repo, member), repo_hash=member.diff_hash,
            )  # fmt: skip
            payload = remote.get(item_id)
            if payload is None:
                findings.append(
                    Finding(key=f"{rtype}:{item_id}", status=Status.MISSING_LIVE, action=Action.CREATE, **base)
                )
                continue
            live_member = member_from_payload(model, payload)
            base.update(live_hash=live_member.diff_hash, live_updated_at=getattr(payload, "updated_at", None))
            if live_member.diff_hash == member.diff_hash:
                findings.append(Finding(key=f"{rtype}:{item_id}", status=Status.IN_SYNC, action=Action.NONE, **base))
                continue
            diffs = member_diffs(member, live_member, plist_ignore)
            if diffs:
                findings.append(
                    Finding(key=f"{rtype}:{item_id}", status=Status.DRIFTED, action=Action.PUSH, diffs=diffs, **base)
                )
            else:
                findings.append(
                    Finding(
                        key=f"{rtype}:{item_id}",
                        status=Status.IN_SYNC,
                        action=Action.NONE,
                        note="Formatting-only differences (whitespace, plist layout or ignored keys)",
                        **base,
                    )  # fmt: skip
                )

        for item_id, payload in remote.items():
            if item_id in local:
                continue
            findings.append(
                Finding(
                    key=f"{rtype}:{item_id}",
                    resource_type=rtype,
                    item_id=item_id,
                    name=payload.name,
                    status=Status.UNMANAGED,
                    action=Action.IMPORT,
                    live_updated_at=getattr(payload, "updated_at", None),
                    note="Exists in the tenant but not in the config repo",
                )  # fmt: skip
            )

        if check_assignments and live.assignments is not None:
            for item_id, member in local.items():
                if item_id in remote:  # missing_live items get assigned by their create push
                    findings.extend(_assignment_findings(rtype, member, live, repo))

    findings.sort(key=lambda f: (f.status is Status.IN_SYNC, f.resource_type, f.name.lower()))
    return ScanResult(
        tenant=tenant,
        started_at=started_at or live.taken_at,
        finished_at=datetime.now(UTC),
        repo_commit=repo.commit,
        repo_dirty=repo.dirty,
        assignments_checked=check_assignments and live.assignments is not None,
        mcp_calls=live.mcp_calls,
        errors=errors,
        findings=findings,
    )


def _assignment_findings(
    rtype: ResourceType, member: MemberBase, live: LiveSnapshot, repo: RepoSnapshot
) -> list[Finding]:
    declared = member.info.ensure_blueprints
    if declared is None:
        return []  # assignments are not managed in code for this item
    assert live.assignments is not None
    actual: set[Assignment] = live.assignments.get(member.id, set())
    base = dict(resource_type=rtype, item_id=member.id, name=member.name, repo_path=_rel(repo, member))

    missing: list[FieldDiff] = []
    unresolved: list[str] = []
    matched: set[Assignment] = set()
    for decl in declared:
        bp_id = live.blueprint_id(decl.blueprint)
        if bp_id is None:
            unresolved.append(decl.blueprint)
            continue
        # A declaration without a node targets the root node; the live data may report the root node's
        # ID, so any assignment on that Blueprint satisfies it. With a node, the node must match when the
        # live data carries node information.
        hits = {a for a in actual if a.blueprint_id == bp_id and (decl.node is None or a.node in (None, decl.node))}
        if hits:
            matched |= hits
        else:
            label = live.blueprints[bp_id].name + (f" (node {decl.node})" if decl.node else "")
            missing.append(FieldDiff(kind="assignment", path=label, repo="assigned", live="not assigned"))

    out: list[Finding] = []
    if unresolved:
        out.append(
            Finding(
                key=f"{rtype}:{member.id}:assignment-error",
                status=Status.ERROR,
                action=Action.NONE,
                note=f"Unknown or ambiguous Blueprint reference(s): {', '.join(unresolved)}",
                **base,
            )  # fmt: skip
        )
    if missing:
        out.append(
            Finding(
                key=f"{rtype}:{member.id}:assign",
                status=Status.ASSIGNMENT_MISSING,
                action=Action.ASSIGN,
                diffs=missing,
                **base,
            )  # fmt: skip
        )
    extra = sorted(actual - matched, key=lambda a: (a.blueprint_id, a.node or ""))
    if extra:
        diffs = [
            FieldDiff(
                kind="assignment",
                path=(live.blueprints[a.blueprint_id].name if a.blueprint_id in live.blueprints else a.blueprint_id)
                + (f" (node {a.node})" if a.node else ""),
                repo="not declared",
                live="assigned",
            )  # fmt: skip
            for a in extra
        ]
        out.append(
            Finding(
                key=f"{rtype}:{member.id}:extra-assign",
                status=Status.ASSIGNMENT_EXTRA,
                action=Action.NONE,
                diffs=diffs,
                note="iructl cannot remove assignments; remove in the Iru console or declare them in ensure_blueprints",
                **base,
            )  # fmt: skip
        )
    return out
