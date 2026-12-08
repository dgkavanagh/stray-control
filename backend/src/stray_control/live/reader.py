"""Build a snapshot of live tenant state from the Iru MCP server."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from iructl.api import BlueprintPayload, CustomAppPayload, CustomProfilePayload, CustomScriptPayload
from pydantic import BaseModel, ValidationError

from ..config import ResourceType
from .mcp_client import LiveClient
from .tool_map import Operation, dig

log = logging.getLogger(__name__)

PAYLOAD_MODELS: dict[ResourceType, type[BaseModel]] = {
    ResourceType.PROFILE: CustomProfilePayload,
    ResourceType.SCRIPT: CustomScriptPayload,
    ResourceType.APP: CustomAppPayload,
}
_OPS = {
    ResourceType.PROFILE: (Operation.LIST_PROFILES, Operation.GET_PROFILE),
    ResourceType.SCRIPT: (Operation.LIST_SCRIPTS, Operation.GET_SCRIPT),
    ResourceType.APP: (Operation.LIST_APPS, Operation.GET_APP),
}


@dataclass(frozen=True)
class Assignment:
    blueprint_id: str
    node: str | None = None


@dataclass
class LiveSnapshot:
    taken_at: datetime
    payloads: dict[ResourceType, dict[str, BaseModel]] = field(default_factory=dict)
    blueprints: dict[str, BlueprintPayload] = field(default_factory=dict)
    # library item id -> assignments; None when assignment data was not collected
    assignments: dict[str, set[Assignment]] | None = None
    errors: list[str] = field(default_factory=list)
    mcp_calls: int = 0

    def blueprint_id(self, ref: str) -> str | None:
        """Resolve an ensure_blueprints reference (UUID or name) to a Blueprint ID."""
        if ref.lower() in self.blueprints:
            return ref.lower()
        matches = [b.id for b in self.blueprints.values() if b.name == ref]
        return matches[0] if len(matches) == 1 else None


class LiveReader:
    def __init__(self, client: LiveClient) -> None:
        self.client = client

    async def snapshot(self, resources: list[ResourceType], *, with_assignments: bool) -> LiveSnapshot:
        snap = LiveSnapshot(taken_at=datetime.now(UTC))
        for rtype in resources:
            try:
                snap.payloads[rtype] = await self._read_type(rtype)
            except Exception as error:  # a failed type must not hide drift in the others
                log.exception("Reading live %s failed", rtype)
                snap.errors.append(f"{rtype}: {error}")
        if with_assignments:
            try:
                await self._read_assignments(snap)
            except Exception as error:
                log.exception("Reading Blueprint assignments failed")
                snap.errors.append(f"assignments: {error}")
                snap.assignments = None
        snap.mcp_calls = self.client.limiter.calls
        return snap

    async def _read_type(self, rtype: ResourceType) -> dict[str, BaseModel]:
        list_op, get_op = _OPS[rtype]
        model = PAYLOAD_MODELS[rtype]
        out: dict[str, BaseModel] = {}
        for row in await self.client.list(list_op):
            try:
                payload = model.model_validate(row)
            except ValidationError:
                # List rows may be summaries; fetch full detail when the map supports it.
                item_id = row.get("id") if isinstance(row, dict) else None
                if item_id is None or not self.client.tool_map.has(get_op):
                    raise
                payload = model.model_validate(await self.client.get(get_op, id=item_id))
            out[payload.id] = payload  # type: ignore[attr-defined]
        return out

    async def _read_assignments(self, snap: LiveSnapshot) -> None:
        for row in await self.client.list(Operation.LIST_BLUEPRINTS):
            bp = BlueprintPayload.model_validate(row)
            snap.blueprints[bp.id] = bp
        spec = self.client.tool_map.spec(Operation.LIST_BLUEPRINT_LIBRARY_ITEMS)
        assignments: dict[str, set[Assignment]] = {}
        for bp_id in snap.blueprints:
            for row in await self.client.list(Operation.LIST_BLUEPRINT_LIBRARY_ITEMS, blueprint_id=bp_id):
                if isinstance(row, str):
                    item_id, node = row, None
                else:
                    item_id = dig(row, spec.item_id_field)
                    node = dig(row, spec.node_field) if spec.node_field else None
                if not item_id:
                    continue
                assignments.setdefault(str(item_id).lower(), set()).add(
                    Assignment(bp_id, str(node).lower() if node else None)
                )
        snap.assignments = assignments


def payload_dict(payload: BaseModel) -> dict[str, Any]:
    return payload.model_dump(mode="json")
