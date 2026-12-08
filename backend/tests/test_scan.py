"""End-to-end drift scans: real iructl repo on disk vs an in-process fake Iru MCP server."""

from __future__ import annotations

import pytest

from iru_orchestrator.drift.models import Action, Status
from iru_orchestrator.live.mcp_client import ReadOnlyViolation
from iru_orchestrator.scan import scan_tenant

from .conftest import (
    APP_ID,
    BP_IOS,
    BP_MAC,
    FILEVAULT_ID,
    SCRIPT_ID,
    WIFI_ID,
    fake_iru_mcp,
    mobileconfig,
    profile_payload,
    write_repo,
)  # fmt: skip

ENSURE = {WIFI_ID: ["Mac Standard"], SCRIPT_ID: [BP_MAC], APP_ID: [BP_MAC]}


def by_key(result):
    return {f.key: f for f in result.findings}


async def test_clean_tenant_is_in_sync(tmp_path, live, make_settings):
    repo = write_repo(tmp_path / "repo", live, ensure=ENSURE)
    settings, tenant = make_settings(repo)

    result = await scan_tenant(settings, tenant, server=fake_iru_mcp(live))

    assert result.errors == []
    assert result.repo_commit and not result.repo_dirty
    assert result.assignments_checked
    assert {f.status for f in result.findings} == {Status.IN_SYNC}, [f for f in result.drift]
    assert len(result.findings) == 4


async def test_detects_every_kind_of_drift(tmp_path, live, make_settings):
    repo = write_repo(tmp_path / "repo", live, ensure={**ENSURE, FILEVAULT_ID: [BP_IOS]})
    settings, tenant = make_settings(repo)

    # Console edits made outside code:
    live["profiles"][0]["profile"] = mobileconfig("Guest", WIFI_ID)  # payload change
    live["profiles"][0]["runs_on_iphone"] = True  # info change
    live["scripts"][0]["script"] += "echo tampered\n"  # script body change
    live["apps"] = []  # app deleted in console
    live["profiles"].append(profile_payload("dddddddd-0000-4000-8000-000000000009", "Console Only"))  # unmanaged
    live["assignments"][BP_MAC].remove(SCRIPT_ID)  # assignment removed
    live["assignments"][BP_IOS].append(WIFI_ID)  # undeclared assignment

    result = await scan_tenant(settings, tenant, server=fake_iru_mcp(live))
    f = by_key(result)

    wifi = f[f"profile:{WIFI_ID}"]
    assert wifi.status is Status.DRIFTED and wifi.action is Action.PUSH
    paths = {(d.kind, d.path) for d in wifi.diffs}
    assert ("info", "runs_on_iphone") in paths and ("content", "profile") in paths
    content = next(d for d in wifi.diffs if d.kind == "content")
    assert any("SSID_STR" in c for c in content.changes)
    assert "-" in content.text_diff and "Corp" in content.text_diff and "+" in content.text_diff

    script = f[f"script:{SCRIPT_ID}"]
    assert script.status is Status.DRIFTED and script.diffs[0].path == "audit"

    assert f[f"app:{APP_ID}"].status is Status.MISSING_LIVE
    assert f[f"app:{APP_ID}"].action is Action.CREATE
    assert f"app:{APP_ID}:assign" not in f  # create push will assign it

    unmanaged = f["profile:dddddddd-0000-4000-8000-000000000009"]
    assert unmanaged.status is Status.UNMANAGED and unmanaged.action is Action.IMPORT

    assert f[f"script:{SCRIPT_ID}:assign"].status is Status.ASSIGNMENT_MISSING
    assert f[f"script:{SCRIPT_ID}:assign"].action is Action.ASSIGN
    assert f[f"profile:{FILEVAULT_ID}:assign"].diffs[0].path == "iOS Standard"

    extra = f[f"profile:{WIFI_ID}:extra-assign"]
    assert extra.status is Status.ASSIGNMENT_EXTRA and extra.action is Action.NONE
    assert extra.diffs[0].path == "iOS Standard"

    # Drift sorts before in-sync items.
    statuses = [x.status is Status.IN_SYNC for x in result.findings]
    assert statuses == sorted(statuses)


async def test_formatting_only_difference_is_in_sync(tmp_path, live, make_settings):
    repo = write_repo(tmp_path / "repo", live)
    settings, tenant = make_settings(repo, preview=False)
    # Same plist, different serialisation (tabs vs spaces) and CRLF script line endings.
    live["profiles"][0]["profile"] = mobileconfig("Corp", WIFI_ID).replace("    ", "  ")
    live["scripts"][0]["script"] = live["scripts"][0]["script"].replace("\n", "\r\n")

    result = await scan_tenant(settings, tenant, server=fake_iru_mcp(live))

    f = by_key(result)
    assert f[f"profile:{WIFI_ID}"].status is Status.IN_SYNC
    assert f[f"profile:{WIFI_ID}"].note and "Formatting-only" in f[f"profile:{WIFI_ID}"].note
    assert f[f"script:{SCRIPT_ID}"].status is Status.IN_SYNC


async def test_plist_ignore_keys(tmp_path, live, make_settings):
    repo = write_repo(tmp_path / "repo", live)
    settings, tenant = make_settings(repo, preview=False)
    live["profiles"][0]["profile"] = live["profiles"][0]["profile"].replace(f"{WIFI_ID}-1", "regenerated-uuid")

    drifted = await scan_tenant(settings, tenant, server=fake_iru_mcp(live))
    assert by_key(drifted)[f"profile:{WIFI_ID}"].status is Status.DRIFTED

    ignored = await scan_tenant(settings, tenant, server=fake_iru_mcp(live), plist_ignore=("PayloadUUID",))
    assert by_key(ignored)[f"profile:{WIFI_ID}"].status is Status.IN_SYNC


async def test_unknown_blueprint_reference_is_an_error_finding(tmp_path, live, make_settings):
    repo = write_repo(tmp_path / "repo", live, ensure={WIFI_ID: ["No Such Blueprint"]})
    settings, tenant = make_settings(repo)

    result = await scan_tenant(settings, tenant, server=fake_iru_mcp(live))

    err = by_key(result)[f"profile:{WIFI_ID}:assignment-error"]
    assert err.status is Status.ERROR and "No Such Blueprint" in err.note


async def test_mapped_mode_scans_although_server_lists_write_tools(tmp_path, live, make_settings):
    """Iru lists every tool whatever the token's permissions; default mode must still scan."""
    repo = write_repo(tmp_path / "repo", live)
    settings, tenant = make_settings(repo)
    assert tenant.mcp.readonly_enforcement == "mapped"
    server = fake_iru_mcp(live, with_write_tool=True)

    result = await scan_tenant(settings, tenant, server=server)

    assert result.errors == []
    assert {f.status for f in result.findings} == {Status.IN_SYNC}
    assert all(not c.startswith(("delete", "update", "create")) for c in server.calls)


async def test_all_mode_blocks_any_write_tool(tmp_path, live, make_settings):
    repo = write_repo(tmp_path / "repo", live)
    settings, tenant = make_settings(repo)
    tenant.mcp.readonly_enforcement = "all"

    with pytest.raises(ReadOnlyViolation, match="delete-custom-profile"):
        await scan_tenant(settings, tenant, server=fake_iru_mcp(live, with_write_tool=True))


async def test_mapped_write_tool_is_blocked(tmp_path, live, make_settings, monkeypatch):
    """A tool map that points an operation at a write tool must stop the scan before any call."""
    from iru_orchestrator.live.tool_map import ToolMap

    original = ToolMap.load

    def bad_map(path):
        tm = original(path)
        tm.operations["get_profile"].tool = "delete-custom-profile"
        return tm

    monkeypatch.setattr(ToolMap, "load", classmethod(lambda cls, p: bad_map(p)))
    repo = write_repo(tmp_path / "repo", live)
    settings, tenant = make_settings(repo)
    server = fake_iru_mcp(live, with_write_tool=True)

    with pytest.raises(ReadOnlyViolation, match="'delete-custom-profile' may change tenant state"):
        await scan_tenant(settings, tenant, server=server)
    assert server.calls == []


async def test_missing_mapped_tool_is_reported(tmp_path, live, make_settings, monkeypatch):
    from iru_orchestrator.live.tool_map import ToolMap

    original = ToolMap.load

    def renamed(path):
        tm = original(path)
        tm.operations["list_scripts"].tool = "get-library-custom-scriptz"
        return tm

    monkeypatch.setattr(ToolMap, "load", classmethod(lambda cls, p: renamed(p)))
    repo = write_repo(tmp_path / "repo", live)
    settings, tenant = make_settings(repo)

    with pytest.raises(ReadOnlyViolation, match="not offered by the server"):
        await scan_tenant(settings, tenant, server=fake_iru_mcp(live))


async def test_failed_live_read_reports_error_not_false_drift(tmp_path, live, make_settings):
    repo = write_repo(tmp_path / "repo", live)
    settings, tenant = make_settings(repo, preview=False)
    live["scripts"] = [{"id": SCRIPT_ID, "name": "summary row missing fields"}]  # no get_script tool in fake

    result = await scan_tenant(settings, tenant, server=fake_iru_mcp(live))

    assert any(e.startswith("script:") for e in result.errors)
    assert not any(f.resource_type == "script" for f in result.findings)
    assert by_key(result)[f"profile:{WIFI_ID}"].status is Status.IN_SYNC


async def test_pagination_follows_next_with_server_capped_pages(tmp_path, live, make_settings):
    """The server picks a page size (3) smaller than we might expect; every item must still be read."""
    live["profiles"].extend(profile_payload(f"eeeeeeee-0000-4000-8000-{i:012d}", f"P{i}") for i in range(7))
    live["_page_size"] = 3
    repo = write_repo(tmp_path / "repo", live)
    settings, tenant = make_settings(repo, preview=False)
    server = fake_iru_mcp(live)

    result = await scan_tenant(settings, tenant, server=server)

    assert sum(1 for f in result.findings if f.resource_type == "profile") == 9
    assert {f.status for f in result.findings} == {Status.IN_SYNC}
    assert server.calls.count("get-library-custom-profiles") == 3  # pages 1-3; page 3 has next=null


async def test_summary_list_rows_fetch_detail(tmp_path, live, make_settings):
    repo = write_repo(tmp_path / "repo", live)
    settings, tenant = make_settings(repo, preview=False)
    full = live["scripts"][0]
    live["_scripts_detail"] = [{**full, "script": full["script"] + "echo changed\n"}]
    live["scripts"] = [{"id": SCRIPT_ID, "name": full["name"]}]  # list returns summaries only

    server = fake_iru_mcp(live)
    result = await scan_tenant(settings, tenant, server=server)

    assert result.errors == []
    assert by_key(result)[f"script:{SCRIPT_ID}"].status is Status.DRIFTED
    assert server.calls.count("get-library-custom-script") == 1
    assert "get-library-custom-profile" not in server.calls  # full rows need no detail call


async def test_permission_denied_is_an_error_not_an_empty_tenant(tmp_path, live, make_settings):
    """Iru reports 403 inside the envelope; it must never read as 'no apps in the tenant'."""
    repo = write_repo(tmp_path / "repo", live)
    settings, tenant = make_settings(repo, preview=False)
    live["_fail"] = {"get-library-custom-apps": 403}

    result = await scan_tenant(settings, tenant, server=fake_iru_mcp(live))

    assert any("app:" in e and "HTTP 403" in e and "permission" in e for e in result.errors), result.errors
    assert not any(f.resource_type == "app" for f in result.findings)  # no false missing_live
    assert by_key(result)[f"profile:{WIFI_ID}"].status is Status.IN_SYNC


async def test_rate_limit_in_envelope_is_retried(tmp_path, live, make_settings):
    repo = write_repo(tmp_path / "repo", live)
    settings, tenant = make_settings(repo, preview=False)
    live["_rate_limit_once"] = {"get-library-custom-scripts"}
    server = fake_iru_mcp(live)

    result = await scan_tenant(settings, tenant, server=server)

    assert result.errors == []
    assert server.calls.count("get-library-custom-scripts") == 2
    assert by_key(result)[f"script:{SCRIPT_ID}"].status is Status.IN_SYNC


async def test_blueprints_follow_connector_next_token(tmp_path, live, make_settings):
    live["blueprints"] += [
        {"id": f"33333333-0000-4000-8000-{i:012d}", "name": f"Extra {i}", "type": "map"} for i in range(3)
    ]
    live["blueprints"].append({"id": "44444444-0000-4000-8000-000000000000", "name": "Last Page", "type": "map"})
    live["assignments"]["44444444-0000-4000-8000-000000000000"] = [FILEVAULT_ID]
    live["_bp_page_size"] = 2
    repo = write_repo(tmp_path / "repo", live, ensure={FILEVAULT_ID: ["Last Page"]})
    settings, tenant = make_settings(repo)
    server = fake_iru_mcp(live)

    result = await scan_tenant(settings, tenant, server=server)

    assert result.errors == []
    assert server.calls.count("get-blueprints") == 3  # 6 Blueprints, 2 per connector page
    assert f"profile:{FILEVAULT_ID}:assign" not in by_key(result)  # found on the last page


async def test_truncated_blueprint_item_list_skips_assignment_checks(tmp_path, live, make_settings):
    repo = write_repo(tmp_path / "repo", live, ensure=ENSURE)
    settings, tenant = make_settings(repo)
    live["_bp_items_truncated"] = True
    live["assignments"][BP_MAC].remove(SCRIPT_ID)  # would be drift, but the data can't be trusted

    result = await scan_tenant(settings, tenant, server=fake_iru_mcp(live))

    assert any(e.startswith("assignments:") and "only part of the results" in e for e in result.errors)
    assert not result.assignments_checked
    assert not any(f.status in (Status.ASSIGNMENT_MISSING, Status.ASSIGNMENT_EXTRA) for f in result.findings)
    assert by_key(result)[f"script:{SCRIPT_ID}"].status is Status.IN_SYNC  # content checks still ran


async def test_unwrapped_response_is_rejected(tmp_path, live, make_settings, monkeypatch):
    """If Iru ever drops the envelope, fail loudly rather than misread the data."""
    from iru_orchestrator.live import mcp_client

    repo = write_repo(tmp_path / "repo", live)
    settings, tenant = make_settings(repo, preview=False)
    original = mcp_client.parse_tool_result
    monkeypatch.setattr(mcp_client, "parse_tool_result", lambda r, t: original(r, t)["invocation"]["response"])

    result = await scan_tenant(settings, tenant, server=fake_iru_mcp(live))

    assert result.findings == []
    assert len(result.errors) == 3 and all("no 'invocation' envelope" in e for e in result.errors)
