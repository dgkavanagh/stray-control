"""Phase 0: discover the Iru MCP tool surface and draft a tool map.

Writes, into the output directory:
  tools.json                 full tools/list (names, descriptions, input schemas, annotations)
  readonly_report.txt        which tools look like they can write, and why
  samples/<tool>.json        response *structure* of read-only, argument-free tools (with --sample):
                             field names, value types and lengths only, no values. --sample-raw keeps
                             the real data and is meant only for a disposable test tenant.
  mcp_tool_map.draft.yaml    best-guess mapping of logical operations to tools - review before use
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Literal

import yaml

from .live.mcp_client import assess_tool
from .live.tool_map import Operation, ToolMap

# (operation, required name words, preferred words) for the heuristic draft.
_HINTS: list[tuple[Operation, set[str], set[str]]] = [
    (Operation.LIST_PROFILES, {"custom", "profile"}, {"list"}),
    (Operation.GET_PROFILE, {"custom", "profile"}, {"get", "retrieve"}),
    (Operation.LIST_SCRIPTS, {"custom", "script"}, {"list"}),
    (Operation.GET_SCRIPT, {"custom", "script"}, {"get", "retrieve"}),
    (Operation.LIST_APPS, {"custom", "app"}, {"list"}),
    (Operation.GET_APP, {"custom", "app"}, {"get", "retrieve"}),
    (Operation.LIST_BLUEPRINTS, {"blueprint"}, {"list"}),
    (Operation.LIST_BLUEPRINT_LIBRARY_ITEMS, {"blueprint", "library"}, {"list", "item"}),
]
_TOPIC = re.compile(r"profile|script|app|blueprint|library|self.?service", re.IGNORECASE)


_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_SAFE_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]{0,63}$")
_ISO_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")


def _string_shape(value: str) -> str:
    """Describe a string without revealing it: length plus a coarse format hint."""
    head = value.lstrip()[:16].lower()
    if _UUID.match(value):
        kind = "uuid"
    elif _ISO_TIME.match(value):
        kind = "datetime"
    elif head.startswith(("<?xml", "<!doctype plist", "<plist")):
        kind = "xml/plist"
    elif head.startswith("#!"):
        kind = "script"
    elif head.startswith(("http://", "https://")):
        kind = "url"
    else:
        kind = "text"
    return f"<{kind} len={len(value)}>"


def redact_shape(data: Any, *, max_items: int = 2) -> Any:
    """Return the structure of a JSON value with every value replaced by its type.

    Keys are kept only when they look like schema field names; keys that look like data
    (IDs, names with spaces, e-mail addresses) are replaced too. Lists keep their length
    and the shape of at most ``max_items`` entries.
    """
    if isinstance(data, dict):
        out: dict[str, Any] = {}
        for index, (key, value) in enumerate(data.items()):
            safe = isinstance(key, str) and _SAFE_KEY.match(key) and not _UUID.match(key)
            out[key if safe else f"<key {index}>"] = redact_shape(value, max_items=max_items)
        return out
    if isinstance(data, list):
        return {"<list len>": len(data), "<items>": [redact_shape(v, max_items=max_items) for v in data[:max_items]]}
    if isinstance(data, bool):
        return "<bool>"
    if isinstance(data, int):
        return "<int>"
    if isinstance(data, float):
        return "<float>"
    if isinstance(data, str):
        return _string_shape(data)
    if data is None:
        return None
    return f"<{type(data).__name__}>"


def _words(name: str) -> set[str]:
    parts = {w.lower() for w in re.split(r"[^a-zA-Z0-9]+|(?<=[a-z0-9])(?=[A-Z])", name) if w}
    return parts | {w.rstrip("s") for w in parts}


# Envelope used by Iru's MCP connector (seen in every sampled response).
IRU_ENVELOPE = {
    "detect": "invocation",
    "data": "invocation.response",
    "outcome": "invocation.outcome",
    "error_code": "invocation.error_code",
    "error_message": "invocation.error_message",
    "status_code": "invocation.properties.status_code",
    "next_token": "invocation.next_token",
    "retry_after": "invocation.retry_after_seconds",
    "error_detail": "detail",
}


def is_iru_envelope(data: Any) -> bool:
    inv = data.get("invocation") if isinstance(data, dict) else None
    return isinstance(inv, dict) and "response" in inv and "outcome" in inv


def draft_tool_map(tools: list[Any], *, enveloped: bool = False) -> dict[str, Any]:
    readable = [t for t in tools if not assess_tool(t).writes]
    operations: dict[str, Any] = {}
    for op, required, preferred in _HINTS:
        best, best_score = None, 0
        for tool in readable:
            words = _words(tool.name) | _words(tool.description or "")
            if not required <= words:
                continue
            required_args = set((tool.input_schema or {}).get("required", []))
            id_args = {a for a in required_args if a == "id" or a.endswith("_id")}
            # Shape constraints: a get takes exactly one ID; a plain list takes none;
            # the per-Blueprint list takes a Blueprint ID.
            if op.value.startswith("get_"):
                if len(id_args) != 1 or required_args - id_args:
                    continue
            elif op is Operation.LIST_BLUEPRINT_LIBRARY_ITEMS:
                if not any("blueprint" in a for a in required_args):
                    continue
            elif required_args:
                continue
            name_words = _words(tool.name)
            # Prefer the most specific name: 'get-blueprints' beats 'get-blueprint-routing'.
            extras = {w for w in name_words - required - preferred - {"get", "list"} if w.rstrip("s") not in required}
            score = 20 + len(preferred & name_words) - len(extras)
            if op is Operation.LIST_BLUEPRINTS and "library" in words:
                score -= 5
            if score > best_score:
                best, best_score = tool, score
        if best is None:
            continue
        props = (best.input_schema or {}).get("properties", {})
        entry: dict[str, Any] = {"tool": best.name, "results": "results"}
        if op.value.startswith("get_"):
            req = (best.input_schema or {}).get("required", [])
            id_arg = next((a for a in req if a == "id" or a.endswith("_id")), "id")
            entry.update(args={id_arg: "{id}"}, results="")
        elif op is Operation.LIST_BLUEPRINT_LIBRARY_ITEMS:
            req = (best.input_schema or {}).get("required", [])
            bp_arg = next((a for a in req if "blueprint" in a), "blueprint_id")
            entry.update(args={bp_arg: "{blueprint_id}"}, item_id_field="id")
        if "next_token" in props:  # connector-side pagination; beats the API's own offset/limit
            entry["pagination"] = {"style": "token", "param": "next_token"}
        elif any(p in props for p in ("offset", "limit")):
            entry["pagination"] = {"style": "offset", "param": "offset", "size_param": "limit", "size": 300}
        elif "cursor" in props:
            entry["pagination"] = {"style": "cursor", "param": "cursor", "next_field": "next"}
        elif "page" in props:
            size_param = next((p for p in ("page_size", "per_page", "limit", "size") if p in props), None)
            entry["pagination"] = {"style": "page", "param": "page", "size_param": size_param, "size": 300}
        operations[op.value] = entry
    draft: dict[str, Any] = {"envelope": dict(IRU_ENVELOPE)} if enveloped else {}
    draft["operations"] = operations
    return draft


SampleMode = Literal["none", "shape", "raw"]


def _write_private(path: Path, text: str) -> None:
    """Write a file readable only by this user (samples can hold tenant data)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    path.chmod(0o600)  # O_CREAT's mode does not apply to a file that already existed


def sample_path(samples_dir: Path, tool_name: str) -> Path:
    """File for a tool's sample. The name comes from the server, so it can never choose the directory."""
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", tool_name).lstrip(".")[:100] or "tool"
    path = samples_dir / f"{safe}.json"
    if path.resolve().parent != samples_dir.resolve():
        raise ValueError(f"unsafe sample file name for tool {tool_name!r}")
    return path


async def discover(client_factory, out_dir: Path, *, sample: SampleMode = "none") -> dict[str, Any]:
    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Empty tool map: discovery calls tools directly via call_raw on read-only tools only.
    async with client_factory(ToolMap(operations={})) as client:  # type: LiveClient
        client.allow_unmapped = True  # sampling calls read-only tools outside any tool map
        tools = client.tools
        _write_private(
            out_dir / "tools.json",
            json.dumps([t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in tools], indent=2),
        )
        assessments = client.assess_tools()
        writers = [a for a in assessments if a.writes]
        report = [f"{len(tools)} tools, {len(writers)} look like they can write.", ""]
        report += [f"WRITE  {a.name}: {a.reason}" for a in writers]
        report += [f"read   {a.name}: {a.reason}" for a in assessments if not a.writes]
        _write_private(out_dir / "readonly_report.txt", "\n".join(report) + "\n")

        sampled: list[str] = []
        enveloped = False
        if sample != "none":
            (out_dir / "samples").mkdir(mode=0o700, exist_ok=True)
            for tool in tools:
                if assess_tool(tool).writes or (tool.input_schema or {}).get("required"):
                    continue
                if not _TOPIC.search(tool.name + " " + (tool.description or "")):
                    continue
                try:
                    data = await client.call_raw(tool.name, {})
                    enveloped = enveloped or is_iru_envelope(data)
                    if sample == "shape":
                        data = redact_shape(data)
                except Exception as error:  # record and move on; discovery is best-effort
                    # Server error text can echo request data, so shape mode keeps only the error type.
                    data = {"_error": type(error).__name__ if sample == "shape" else str(error)}
                _write_private(
                    sample_path(out_dir / "samples", tool.name), json.dumps(data, indent=2, default=str)[:200_000]
                )
                sampled.append(tool.name)

        draft = draft_tool_map(tools, enveloped=enveloped)
        _write_private(
            out_dir / "mcp_tool_map.draft.yaml",
            "# DRAFT generated by 'strayctl discover' - verify every entry against tools.json and samples/\n"
            + yaml.safe_dump(draft, sort_keys=False),
        )
    missing = [op.value for op in Operation if op.value not in draft["operations"]]
    return {
        "tools": len(tools),
        "write_tools": [a.name for a in writers],
        "sampled": sampled,
        "sample_mode": sample,
        "mapped": list(draft["operations"]),
        "unmapped": missing,
        "out_dir": str(out_dir),
    }
