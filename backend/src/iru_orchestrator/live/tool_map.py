"""Mapping of logical read operations to concrete Iru MCP tool names.

The Iru MCP tool names are not documented, so they live in data (iru_orchestrator/mcp_tool_map.yaml)
rather than code. ``iru-orch discover`` dumps the real tool list for filling this in.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field


class Operation(StrEnum):
    LIST_PROFILES = "list_profiles"
    GET_PROFILE = "get_profile"
    LIST_SCRIPTS = "list_scripts"
    GET_SCRIPT = "get_script"
    LIST_APPS = "list_apps"
    GET_APP = "get_app"
    LIST_BLUEPRINTS = "list_blueprints"
    LIST_BLUEPRINT_LIBRARY_ITEMS = "list_blueprint_library_items"


class Pagination(BaseModel):
    """How to walk a paginated list tool.

    * ``none``   one call returns everything. If the response still carries a non-empty
                 ``next_field`` the result is truncated, which is reported as an error.
    * ``offset`` pass ``param`` (offset) and ``size_param`` (limit)
    * ``page``   pass ``param`` = 1, 2, ...
    * ``cursor`` pass the value found at ``next_field`` back as ``param``
    * ``token``  server-side pagination: pass the envelope's next_token back as ``param``

    offset/page stop when the response's ``next_field`` is empty (or, if the response has no such
    field, on an empty page); cursor/token stop when there is no next value.
    """

    style: Literal["none", "offset", "page", "cursor", "token"] = "none"
    param: str = "offset"
    size_param: str | None = "limit"
    size: int = Field(default=300, ge=1)
    next_field: str = "next"
    max_pages: int = Field(default=200, ge=1)


class Envelope(BaseModel):
    """Where a wrapped tool response keeps its data, status and paging token.

    Iru's MCP connector wraps every API response (see iru_orchestrator/mcp_tool_map.yaml). A call counts
    as failed when ``error_code`` or ``error_message`` is set or ``status_code`` >= 400.
    """

    detect: str = Field(description="Key whose presence marks a wrapped response")
    data: str
    outcome: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    status_code: str | None = None
    next_token: str | None = None
    retry_after: str | None = None
    error_detail: str | None = Field(default=None, description="Error text inside the data, e.g. 'detail'")


class ToolSpec(BaseModel):
    tool: str
    args: dict[str, Any] = Field(default_factory=dict, description="Values may use {placeholders}")
    results: str = Field(default="", description="Dotted path to the item list/object; '' = whole response")
    pagination: Pagination = Field(default_factory=Pagination)
    # For list_blueprint_library_items: where the library item ID / assignment node live in each row.
    item_id_field: str = "id"
    node_field: str | None = None

    def render_args(self, **params: Any) -> dict[str, Any]:
        def render(value: Any) -> Any:
            if isinstance(value, str) and value.startswith("{") and value.endswith("}"):
                key = value[1:-1]
                if key not in params:
                    raise KeyError(f"Tool {self.tool}: missing parameter '{key}'")
                return params[key]
            if isinstance(value, str):
                return value.format(**params)
            if isinstance(value, dict):
                return {k: render(v) for k, v in value.items()}
            return value

        return {k: render(v) for k, v in self.args.items()}


class ToolMap(BaseModel):
    envelope: Envelope | None = None
    operations: dict[Operation, ToolSpec]

    def spec(self, operation: Operation) -> ToolSpec:
        try:
            return self.operations[operation]
        except KeyError as error:
            raise KeyError(
                f"Tool map has no entry for '{operation}'. Run 'iru-orch discover' and update it."
            ) from error

    def has(self, operation: Operation) -> bool:
        return operation in self.operations

    @classmethod
    def load(cls, path: Path) -> ToolMap:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return cls.model_validate(data)


def dig(data: Any, dotted: str) -> Any:
    """Follow a dotted path ('a.b.0.c') through dicts and lists; '' returns data unchanged."""
    if not dotted:
        return data
    current = data
    for part in dotted.split("."):
        if isinstance(current, list) and part.isdigit():
            current = current[int(part)]
        elif isinstance(current, dict):
            current = current.get(part)
        else:
            return None
        if current is None:
            return None
    return current
