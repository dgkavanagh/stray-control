"""Shared fixtures: a real iructl repo on disk and an in-process fake Iru MCP server."""

from __future__ import annotations

import copy
import plistlib
import subprocess
from pathlib import Path
from typing import Any

import pytest
from iructl.api import CustomAppPayload, CustomProfilePayload, CustomScriptPayload
from iructl.repository import BlueprintAssignment, CustomApp, CustomProfile, CustomScript
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from iru_orchestrator.config import Settings, TenantConfig
from iru_orchestrator.live.tool_map import ToolMap

TOOL_MAP = Path(__file__).resolve().parents[1] / "src" / "iru_orchestrator" / "mcp_tool_map.yaml"

BP_MAC = "11111111-1111-4111-8111-111111111111"
BP_IOS = "22222222-2222-4222-8222-222222222222"
WIFI_ID = "aaaaaaaa-0000-4000-8000-000000000001"
FILEVAULT_ID = "aaaaaaaa-0000-4000-8000-000000000002"
SCRIPT_ID = "bbbbbbbb-0000-4000-8000-000000000001"
APP_ID = "cccccccc-0000-4000-8000-000000000001"
TS = "2026-11-01T10:00:00Z"


def mobileconfig(ssid: str, uuid: str) -> str:
    data = {
        "PayloadContent": [{"PayloadType": "com.apple.wifi.managed", "SSID_STR": ssid, "PayloadUUID": uuid + "-1"}],
        "PayloadDisplayName": "Wi-Fi",
        "PayloadIdentifier": f"com.example.{uuid}",
        "PayloadType": "Configuration",
        "PayloadUUID": uuid,
        "PayloadVersion": 1,
    }
    return plistlib.dumps(data).decode().expandtabs(4)


def profile_payload(item_id: str, name: str, ssid: str = "Corp", **kw: Any) -> dict[str, Any]:
    return {
        "id": item_id, "name": name, "active": True, "profile": mobileconfig(ssid, item_id),
        "mdm_identifier": f"com.kandji.profile.custom.{item_id}", "created_at": TS, "updated_at": TS,
        "runs_on_mac": True, "runs_on_iphone": False, "runs_on_ipad": False, "runs_on_tv": False,
        "runs_on_vision": False, **kw,
    }  # fmt: skip


def script_payload(**kw: Any) -> dict[str, Any]:
    return {
        "id": SCRIPT_ID, "name": "Set Timezone", "active": True, "execution_frequency": "every_day",
        "restart": False, "script": "#!/bin/zsh\nsystemsetup -settimezone UTC\n", "remediation_script": "",
        "created_at": TS, "updated_at": TS, "show_in_self_service": False, **kw,
    }  # fmt: skip


def app_payload(**kw: Any) -> dict[str, Any]:
    return {
        "id": APP_ID, "name": "Tool", "sha256": "ab" * 32, "file_key": "companies/x/library/Tool_9f3e2a.pkg",
        "file_url": "https://example.invalid/Tool.pkg", "file_size": 1024, "file_updated": TS,
        "install_type": "package", "install_enforcement": "install_once", "unzip_location": "",
        "restart": False, "audit_script": "", "preinstall_script": "", "postinstall_script": "echo done\n",
        "active": True, "created_at": TS, "updated_at": TS, "show_in_self_service": False, **kw,
    }  # fmt: skip


def baseline_live() -> dict[str, Any]:
    return {
        "profiles": [profile_payload(WIFI_ID, "Corp Wi-Fi"), profile_payload(FILEVAULT_ID, "FileVault", "Vault")],
        "scripts": [script_payload()],
        "apps": [app_payload()],
        "blueprints": [
            {"id": BP_MAC, "name": "Mac Standard", "type": "classic"},
            {"id": BP_IOS, "name": "iOS Standard", "type": "classic"},
        ],
        "assignments": {BP_MAC: [WIFI_ID, SCRIPT_ID, APP_ID], BP_IOS: []},
    }


def write_repo(root: Path, live: dict[str, Any], ensure: dict[str, list[str]] | None = None) -> Path:
    """Create an iructl repo equivalent to `iructl pull --all` of the given live data."""
    root.mkdir(parents=True, exist_ok=True)
    (root / ".iructl").write_text("")
    ensure = ensure or {}
    for model, payload_cls, rows in (
        (CustomProfile, CustomProfilePayload, live["profiles"]),
        (CustomScript, CustomScriptPayload, live["scripts"]),
        (CustomApp, CustomAppPayload, live["apps"]),
    ):
        for row in rows:
            member = model.from_api_payload(payload_cls.model_validate(row))
            if member.id in ensure:
                member.info.ensure_blueprints = [BlueprintAssignment(blueprint=b) for b in ensure[member.id]]
            member.ensure_paths(root)
            member.write()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init"],
        check=True,
    )
    return root


RO = ToolAnnotations(read_only_hint=True)


def iru_envelope(
    tool: str, response: Any, *, status: int = 200, next_token: str | None = None, retry_after: float | None = None
) -> dict[str, Any]:
    """The wrapper Iru's MCP connector puts around every API response (shape from discovery samples)."""
    failed = status >= 400
    return {
        "connector_slug": "kandji", "connector_version": "1.4.0", "target_tenant_slug": "example-tenant",
        "operation": tool, "duration_ms": 12,
        "started_at": "2026-12-08T16:31:00.000000Z", "completed_at": "2026-12-08T16:31:00.012000Z",
        "invocation": {
            "tenant_id": "00000000-0000-4000-8000-000000000000",
            "connector_id": "00000000-0000-4000-8000-000000000001",
            "connector_version_id": "00000000-0000-4000-8000-000000000002",
            "connector_version_operation_id": "00000000-0000-4000-8000-000000000003",
            "connection_id": "00000000-0000-4000-8000-000000000004",
            "outcome": "client_error" if failed else "success",
            "error_message": f"Upstream API returned HTTP {status}" if failed else None,
            "error_code": "upstream_error" if failed else None,
            "failure_source": "upstream" if failed else None,
            "external_duration_ms": 9,
            "properties": {"type": "http", "request_method": "GET", "request_url": f"https://x.invalid/{tool}",
                           "status_code": status},
            "response": response,
            "next_token": next_token,
            "result_field": None,
            "retry_after_seconds": retry_after,
        },
    }  # fmt: skip


def fake_iru_mcp(live: dict[str, Any], *, with_write_tool: bool = False) -> MCPServer:
    """An in-process MCP server mimicking Iru's: real tool names, the connector envelope, API paging.

    Test knobs in ``live``: _page_size (Library list page size, default 300), _bp_page_size (connector
    page size for get-blueprints), _fail {tool: status}, _rate_limit_once {tool}, _bp_items_truncated.
    """
    server = MCPServer("fake-iru")
    calls: list[str] = []
    server.calls = calls  # type: ignore[attr-defined]

    def respond(tool: str, response: Any, **kw: Any) -> dict[str, Any]:
        calls.append(tool)
        if tool in live.get("_rate_limit_once", set()):
            live["_rate_limit_once"].discard(tool)
            return iru_envelope(tool, {"detail": "Request was throttled."}, status=429, retry_after=0.01)
        status = live.get("_fail", {}).get(tool)
        if status:
            return iru_envelope(tool, {"detail": "You do not have permission to perform this action."}, status=status)
        return iru_envelope(tool, response, **kw)

    def lister(name: str, key: str):
        def fn(page: int = 1) -> dict:
            rows, size = live[key], live.get("_page_size", 300)
            chunk = rows[(page - 1) * size : page * size]
            more = page * size < len(rows)
            return respond(name, {
                "count": len(rows), "next": f"https://x.invalid/{name}?page={page + 1}" if more else None,
                "previous": None, "results": copy.deepcopy(chunk),
            })  # fmt: skip

        server.add_tool(fn, name=name, annotations=RO)

    lister("get-library-custom-profiles", "profiles")
    lister("get-library-custom-scripts", "scripts")
    lister("get-library-custom-apps", "apps")

    @server.tool(name="get-blueprints", annotations=RO)
    def get_blueprints(next_token: str | None = None) -> dict:
        rows, size = live["blueprints"], live.get("_bp_page_size", 1000)
        start = int(next_token or 0)
        more = start + size < len(rows)
        return respond("get-blueprints", {"count": len(rows), "next": None, "previous": None,
                                          "results": copy.deepcopy(rows[start : start + size])},
                       next_token=str(start + size) if more else None)  # fmt: skip

    @server.tool(name="get-blueprint-routing", annotations=RO)
    def get_blueprint_routing() -> dict:
        return respond("get-blueprint-routing", {"enrollment_code": {"code": "x"}})

    @server.tool(name="get-blueprints-list-library-items", annotations=RO)
    def list_bp_items(blueprint_id: str) -> dict:
        names = {r["id"]: r["name"] for k in ("profiles", "scripts", "apps") for r in live[k]}
        items = [{"id": i, "name": names.get(i, "?")} for i in live["assignments"].get(blueprint_id, [])]
        nxt = "https://x.invalid/next?page=2" if live.get("_bp_items_truncated") else None
        return respond(
            "get-blueprints-list-library-items", {"count": len(items), "next": nxt, "previous": None, "results": items}
        )

    # Single-item tools, as on the real server. Detail comes from live["_<type>_detail"] when a test
    # sets it (summary-only list rows), otherwise from the list rows themselves.
    def getter(name: str, key: str):
        def fn(library_item_id: str) -> dict:
            rows = live.get(f"_{key}_detail") or live[key]
            return respond(name, copy.deepcopy(next(r for r in rows if r["id"] == library_item_id)))

        server.add_tool(fn, name=name, annotations=RO)

    getter("get-library-custom-profile", "profiles")
    getter("get-library-custom-script", "scripts")
    getter("get-library-custom-app", "apps")

    if with_write_tool:

        @server.tool(name="delete-custom-profile", annotations=ToolAnnotations(destructive_hint=True))
        def delete_profile(library_item_id: str) -> str:
            raise AssertionError("write tool must never be called")

    return server


@pytest.fixture
def tool_map() -> ToolMap:
    return ToolMap.load(TOOL_MAP)


@pytest.fixture
def live() -> dict[str, Any]:
    return baseline_live()


@pytest.fixture
def make_settings(tmp_path: Path):
    def make(repo: Path, *, preview: bool = True) -> tuple[Settings, TenantConfig]:
        tenant = TenantConfig.model_validate(
            {
                "name": "test",
                "preview": preview,
                "mcp": {"url": "https://t.connect.iru.com/mcp", "profile_id": "p", "api_key_ref": "env:UNUSED"},
                "iructl": {"tenant_url": "https://t.api.iru.com", "token_ref": "env:UNUSED"},
                "repo": {"path": str(repo)},
            }
        )
        settings = Settings(tool_map=TOOL_MAP, data_dir=tmp_path / "data", tenants=[tenant])
        return settings, tenant

    return make
