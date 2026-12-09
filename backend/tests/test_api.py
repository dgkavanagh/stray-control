"""API + store: scans run against the fake Iru MCP server and are persisted, queried and diffed."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from stray_control.api.app import create_app
from stray_control.api.auth import SessionTokenAuth
from stray_control.cli import main
from stray_control.scan import scan_tenant
from stray_control.store.db import Store
from stray_control.store.models import ScanStatus

from .conftest import BP_MAC, SCRIPT_ID, WIFI_ID, fake_iru_mcp, mobileconfig, write_repo

TOKEN = "test-session-token"
H = {"X-Strayctl": "1"}
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def drifted(tmp_path, live, make_settings):
    repo = write_repo(tmp_path / "repo", live, ensure={WIFI_ID: ["Mac Standard"], SCRIPT_ID: [BP_MAC]})
    settings, tenant = make_settings(repo)
    live["profiles"][0]["profile"] = mobileconfig("Guest", WIFI_ID)
    live["scripts"][0]["script"] += "echo tampered\n"
    return settings, tenant, live


def make_client(settings, live, *, scan_fn=None, store=None, auth_headers=AUTH):
    async def fake_scan(s, t):
        return await scan_tenant(s, t, server=fake_iru_mcp(live))

    app = create_app(
        settings, store=store or Store("sqlite://"), scan_fn=scan_fn or fake_scan, auth=SessionTokenAuth(TOKEN)
    )
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765", headers=auth_headers
    )


async def wait_done(client: httpx.AsyncClient, scan_id: int) -> dict:
    for _ in range(200):
        scan = (await client.get(f"/api/scans/{scan_id}")).json()
        if scan["status"] != ScanStatus.RUNNING:
            return scan
        await asyncio.sleep(0.02)
    raise AssertionError("scan did not finish")


async def test_scan_is_persisted_and_queryable(drifted):
    settings, _, live = drifted
    async with make_client(settings, live) as c:
        tenants = (await c.get("/api/tenants")).json()
        assert tenants[0]["name"] == "test" and tenants[0]["latest_scan"] is None
        assert "mcp" not in tenants[0] and "url" not in str(tenants[0])  # no endpoints or secret refs exposed

        started = await c.post("/api/tenants/test/scans", headers=H)
        assert started.status_code == 202 and started.json()["status"] == "running"
        scan = await wait_done(c, started.json()["id"])
        assert scan["status"] == "completed" and scan["errors"] == []
        assert scan["counts"]["drifted"] == 2 and scan["finished_at"].endswith("Z")

        tenant = (await c.get("/api/tenants/test")).json()
        assert tenant["latest_completed_scan"]["id"] == scan["id"] and not tenant["scanning"]
        assert (await c.get("/api/tenants/test/scans")).json()["total"] == 1

        page = (await c.get(f"/api/scans/{scan['id']}/findings")).json()
        assert page["total"] == sum(scan["counts"].values())
        drift = (await c.get(f"/api/scans/{scan['id']}/findings", params={"drift_only": True})).json()
        assert {f["status"] for f in drift["items"]} == {"drifted"} and drift["total"] == 2
        scripts = (await c.get(f"/api/scans/{scan['id']}/findings", params={"resource_type": "script"})).json()
        assert {f["resource_type"] for f in scripts["items"]} == {"script"}
        search = (await c.get(f"/api/scans/{scan['id']}/findings", params={"q": "WI-FI"})).json()
        assert [f["name"] for f in search["items"]] == ["Corp Wi-Fi"]

        script = next(f for f in drift["items"] if f["resource_type"] == "script")
        detail = (await c.get(f"/api/findings/{script['id']}")).json()
        assert detail["tenant"] == "test" and detail["action"] == "push"
        diff = detail["diffs"][0]
        assert diff["kind"] == "content" and "+echo tampered" in diff["text_diff"]


async def test_second_scan_while_running_is_refused(drifted):
    settings, _, live = drifted
    gate = asyncio.Event()

    async def slow(s, t):
        await gate.wait()
        return await scan_tenant(s, t, server=fake_iru_mcp(live))

    async with make_client(settings, live, scan_fn=slow) as c:
        first = await c.post("/api/tenants/test/scans", headers=H)
        assert (await c.get("/api/tenants/test")).json()["scanning"] is True
        assert (await c.post("/api/tenants/test/scans", headers=H)).status_code == 409
        gate.set()
        await wait_done(c, first.json()["id"])
        assert (await c.post("/api/tenants/test/scans", headers=H)).status_code == 202


async def test_failed_scan_is_recorded(drifted):
    settings, _, live = drifted

    async def boom(s, t):
        raise RuntimeError("repo unreachable")

    async with make_client(settings, live, scan_fn=boom) as c:
        started = await c.post("/api/tenants/test/scans", headers=H)
        scan = await wait_done(c, started.json()["id"])
        assert scan["status"] == "failed" and scan["errors"] == ["repo unreachable"]
        assert (await c.get(f"/api/scans/{scan['id']}/findings")).json()["total"] == 0


async def test_guards(drifted):
    settings, tenant, live = drifted
    async with make_client(settings, live) as c:
        assert (await c.post("/api/tenants/test/scans")).status_code == 403  # no CSRF header
        assert (await c.post("/api/tenants/nope/scans", headers=H)).status_code == 404
        assert (await c.get("/api/scans/999")).status_code == 404
        assert (await c.get("/api/findings/999")).status_code == 404
        assert (await c.get("/api/nothing-here")).status_code == 404
        assert (await c.get("/api/health")).json()["mode"] == "local"
        rebinding = await c.get("/api/health", headers={"Host": "evil.example:8765"})
        assert rebinding.status_code == 400

    tenant.mcp.api_key_ref = "prompt:Key"
    async with make_client(settings, live) as c:
        refused = await c.post("/api/tenants/test/scans", headers=H)
        assert refused.status_code == 422 and "terminal" in refused.json()["detail"]


async def test_history_survives_restart_and_interrupted_scans_fail(tmp_path, drifted):
    settings, tenant, live = drifted
    url = f"sqlite:///{tmp_path / 'scans.db'}"
    store = Store(url)
    done = store.start_scan("test")
    store.complete_scan(done.id, await scan_tenant(settings, tenant, server=fake_iru_mcp(live)))
    stuck = store.start_scan("test")

    reopened = Store(url)
    assert reopened.fail_interrupted() == 1
    assert reopened.get_scan(stuck.id).status == ScanStatus.FAILED
    scans, total = reopened.list_scans("test")
    assert total == 2 and scans[0].id == stuck.id
    findings, count = reopened.list_findings(done.id, drift_only=True)
    assert count == 2 and findings[0].diffs


def test_serve_refuses_non_loopback_in_local_mode(tmp_path, capsys):
    cfg = tmp_path / "c.yaml"
    cfg.write_text("mode: local\n")
    assert main(["--config", str(cfg), "serve", "--host", "0.0.0.0"]) == 2
    assert "loopback" in capsys.readouterr().err


async def test_demo_app_serves_synthetic_history():
    from stray_control.demo import create_demo_app

    transport = httpx.ASGITransport(app=create_demo_app(SessionTokenAuth(TOKEN)))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765", headers=AUTH) as c:
        tenants = {t["name"]: t for t in (await c.get("/api/tenants")).json()}
        assert set(tenants) == {"demo-dev", "demo-prod"}
        assert tenants["demo-dev"]["latest_scan"]["counts"]["drifted"] == 2
        assert tenants["demo-prod"]["latest_scan"]["counts"] == {"in_sync": 2}
        started = await c.post("/api/tenants/demo-dev/scans", headers=H)
        assert (await wait_done(c, started.json()["id"]))["status"] == "completed"
        scan_id = tenants["demo-dev"]["latest_scan"]["id"]
        drift = (await c.get(f"/api/scans/{scan_id}/findings", params={"drift_only": True})).json()
        detail = (await c.get(f"/api/findings/{drift['items'][0]['id']}")).json()
        assert detail["diffs"][-1]["text_diff"]


def test_demo_refuses_non_loopback(capsys):
    assert main(["serve", "--demo", "--host", "0.0.0.0"]) == 2


async def test_paging_parameters_are_accepted():
    """Regression: explicit limit/offset used to 500 (annotations unresolvable under postponed evaluation)."""
    from stray_control.demo import create_demo_app

    transport = httpx.ASGITransport(app=create_demo_app(SessionTokenAuth(TOKEN)))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765", headers=AUTH) as c:
        scans = await c.get("/api/tenants/demo-dev/scans", params={"limit": 2, "offset": 1})
        assert scans.status_code == 200 and len(scans.json()["items"]) == 2 and scans.json()["total"] == 6
        found = await c.get("/api/scans/1/findings", params={"limit": 1, "offset": 1})
        assert found.status_code == 200 and len(found.json()["items"]) == 1
        assert (await c.get("/api/scans/1/findings", params={"limit": 0})).status_code == 422


async def test_api_requires_the_session_token(drifted):
    settings, _, live = drifted
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Basic {TOKEN}"}):
        async with make_client(settings, live, auth_headers=headers) as c:
            for path in ("/api/tenants", "/api/scans/1", "/api/findings/1", "/api/nope"):
                assert (await c.get(path)).status_code == 401
            assert (await c.post("/api/tenants/test/scans", headers=H)).status_code == 401
            assert (await c.get("/api/health")).status_code == 200  # no data; lets the UI detect the server
    async with make_client(settings, live) as c:
        assert (await c.get("/api/tenants")).status_code == 200


def test_server_mode_needs_an_auth_provider():
    from stray_control.config import Mode, Settings

    with pytest.raises(ValueError):  # server mode requires oidc first
        Settings(mode="server")
    settings = Settings.model_construct(mode=Mode.SERVER)  # skip validation: only the app-level guard is under test
    with pytest.raises(RuntimeError, match="auth provider"):
        create_app(settings, store=Store("sqlite://"))


async def test_security_headers_and_no_third_party_docs(drifted):
    settings, _, live = drifted
    async with make_client(settings, live) as c:
        for path in ("/api/health", "/api/tenants", "/api/missing", "/"):
            r = await c.get(path)
            assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff"
            assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
            assert "http" not in r.headers["content-security-policy"]  # no third-party origins
        assert (await c.get("/api/tenants")).headers["cache-control"] == "no-store"
        for path in ("/api/docs", "/api/openapi.json", "/docs", "/redoc"):
            assert "swagger" not in (await c.get(path)).text.lower()


async def test_only_loopback_host_names_are_accepted(drifted):
    """DNS-rebinding guard: a page must reach the API under a loopback name; 'testserver' is not one."""
    settings, _, live = drifted
    async with make_client(settings, live) as c:
        for host, expected in (
            ("127.0.0.1:8765", 200), ("localhost:8765", 200), ("[::1]:8765", 200),
            ("testserver", 400), ("evil.example", 400), ("localhost.evil.example", 400), ("127.0.0.1.", 400),
        ):  # fmt: skip
            assert (await c.get("/api/health", headers={"host": host})).status_code == expected, host


async def test_odd_paths_fall_back_to_the_ui_not_a_500(drifted, tmp_path, monkeypatch):
    from stray_control.api import app as app_module

    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<!doctype html>ui")
    (web / "favicon.svg").write_text("<svg/>")
    monkeypatch.setattr(app_module, "WEB_DIR", web)
    settings, _, live = drifted
    async with make_client(settings, live) as c:
        for path in ("/%00", "/a%00b", "/" + "x" * 5000, "/..%2f..%2f..%2fetc/passwd", "/tenants/test"):
            r = await c.get(path)
            assert r.status_code == 200 and r.text == "<!doctype html>ui", path
        assert (await c.get("/favicon.svg")).text == "<svg/>"
