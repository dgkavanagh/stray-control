"""The remediation endpoint: who may call it, what the UI is offered, and that every refusal changes nothing."""

from __future__ import annotations

import httpx
import pytest

from stray_control.api.app import create_app
from stray_control.api.auth import Principal, SessionTokenAuth
from stray_control.scan import scan_tenant

from .conftest import WIFI_ID, fake_iru_mcp
from .test_api import AUTH, H, wait_done
from .test_remediation import Scenario, scenario  # noqa: F401  (the fixture)

__all__ = ["scenario"]


class ViewerAuth:
    def authenticate(self, request):
        return Principal(name="viewer", roles=frozenset({"viewer"}))


def client_for(s: Scenario, *, auth=None, headers=None) -> httpx.AsyncClient:
    async def fake_scan(settings, tenant):
        return await scan_tenant(settings, tenant, server=fake_iru_mcp(s.live))

    app = create_app(
        s.settings, store=s.store, scan_fn=fake_scan, auth=auth or SessionTokenAuth("test-session-token"),
        remediator=s.remediator,
    )  # fmt: skip
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765",
        headers={**(AUTH if headers is None else headers)},
    )  # fmt: skip


async def scanned(c: httpx.AsyncClient, tenant: str = "test") -> tuple[dict, dict]:
    """Run a scan and return (scan, the Wi-Fi finding's detail)."""
    started = await c.post(f"/api/tenants/{tenant}/scans", headers=H)
    assert started.status_code == 202, started.text
    scan = await wait_done(c, started.json()["id"])
    assert scan["status"] == "completed", scan
    rows = (await c.get(f"/api/scans/{scan['id']}/findings", params={"q": "wi-fi"})).json()["items"]
    detail = (await c.get(f"/api/findings/{rows[0]['id']}")).json()
    return scan, detail


def body(detail: dict, **extra) -> dict:
    return {"repo_hash": detail["repo_hash"], "live_hash": detail["live_hash"], **extra}


async def test_a_drifted_finding_is_offered_a_push_and_a_confirmed_push_runs(scenario):  # noqa: F811
    async with client_for(scenario) as c:
        _, detail = await scanned(c)
        plan = detail["remediation"]
        assert plan["offered"] and plan["eligible"] and plan["reason"] is None
        assert plan["command"] == f"iructl profile push --force --id={WIFI_ID}"
        assert plan["environment"] == "dev" and plan["confirm_tenant"] is False
        assert detail["repo_commit"]
        assert (await c.get("/api/tenants/test")).json()["remediation_enabled"] is True

        done = await c.post(f"/api/findings/{detail['id']}/remediate", json=body(detail), headers=H)

        assert done.status_code == 200, done.text
        result = done.json()
        assert result["ok"] and result["exit_code"] == 0 and "pushed" in result["output"] and result["ran"]
        assert result["rescan_id"] is not None
        assert scenario.called()["argv"][-1] == f"--id={WIFI_ID}"
        (row,) = scenario.audit()
        assert row.principal == "local" and row.status == "succeeded"
        history = (await c.get("/api/tenants/test/remediations")).json()
        assert [(h["id"], h["status"], h["item_id"]) for h in history] == [(row.id, "succeeded", WIFI_ID)]
        await wait_done(c, result["rescan_id"])


async def test_an_in_sync_finding_is_not_offered_anything(scenario):  # noqa: F811
    async with client_for(scenario) as c:
        scan, _ = await scanned(c)
        rows = (await c.get(f"/api/scans/{scan['id']}/findings", params={"status": "in_sync"})).json()["items"]
        detail = (await c.get(f"/api/findings/{rows[0]['id']}")).json()
        assert detail["remediation"]["offered"] is False
        done = await c.post(f"/api/findings/{detail['id']}/remediate", json=body(detail), headers=H)
        assert done.status_code in (409, 422) and scenario.called() is None


async def test_remediation_needs_the_session_token_and_the_csrf_header(scenario):  # noqa: F811
    async with client_for(scenario) as c:
        _, detail = await scanned(c)
        url = f"/api/findings/{detail['id']}/remediate"
        async with client_for(scenario, headers={}) as anonymous:
            assert (await anonymous.post(url, json=body(detail), headers=H)).status_code == 401
        assert (await c.post(url, json=body(detail))).status_code == 403  # no X-Strayctl
        assert scenario.called() is None and scenario.audit() == []


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
async def test_browser_requests_from_other_sites_are_refused(scenario, site):  # noqa: F811
    async with client_for(scenario) as c:
        _, detail = await scanned(c)
        headers = {**H, "Sec-Fetch-Site": site}
        assert (
            await c.post(f"/api/findings/{detail['id']}/remediate", json=body(detail), headers=headers)
        ).status_code == 403
        assert (await c.get("/api/tenants", headers={"Sec-Fetch-Site": site})).status_code == 403
        same = {"Sec-Fetch-Site": "same-origin"}
        assert (await c.get("/api/tenants", headers=same)).status_code == 200
        assert scenario.called() is None


async def test_an_account_without_the_admin_role_cannot_change_a_tenant(scenario):  # noqa: F811
    async with client_for(scenario) as admin:
        _, detail = await scanned(admin)
    async with client_for(scenario, auth=ViewerAuth(), headers={}) as c:
        plan = (await c.get(f"/api/findings/{detail['id']}")).json()["remediation"]
        assert plan["offered"] and not plan["eligible"] and "may not change" in plan["reason"]
        done = await c.post(f"/api/findings/{detail['id']}/remediate", json=body(detail), headers=H)
        assert done.status_code == 409 and scenario.called() is None


async def test_a_tenant_that_has_not_opted_in_is_refused(scenario):  # noqa: F811
    scenario.tenant.iructl.enabled = False
    async with client_for(scenario) as c:
        _, detail = await scanned(c)
        assert "not enabled" in detail["remediation"]["reason"]
        assert (await c.get("/api/tenants/test")).json()["remediation_enabled"] is False
        done = await c.post(f"/api/findings/{detail['id']}/remediate", json=body(detail), headers=H)
        assert done.status_code == 409 and scenario.called() is None and scenario.audit() == []


async def test_only_the_latest_completed_scan_can_be_acted_on(scenario):  # noqa: F811
    async with client_for(scenario) as c:
        _, old = await scanned(c)
        await scanned(c)
        again = await c.get(f"/api/findings/{old['id']}")
        assert "latest completed scan" in again.json()["remediation"]["reason"]
        done = await c.post(f"/api/findings/{old['id']}/remediate", json=body(old), headers=H)
        assert done.status_code == 409 and scenario.called() is None


async def test_a_dirty_repository_at_scan_time_blocks_the_offer(scenario):  # noqa: F811
    (scenario.repo / "scratch.txt").write_text("untracked")
    async with client_for(scenario) as c:
        _, detail = await scanned(c)
        assert "uncommitted" in detail["remediation"]["reason"]
        done = await c.post(f"/api/findings/{detail['id']}/remediate", json=body(detail), headers=H)
        assert done.status_code == 409 and scenario.called() is None


async def test_outside_dev_the_tenant_name_must_be_typed(scenario):  # noqa: F811
    scenario.tenant.environment = "prod"
    async with client_for(scenario) as c:
        _, detail = await scanned(c)
        assert detail["remediation"]["confirm_tenant"] is True
        url = f"/api/findings/{detail['id']}/remediate"
        for typed in ({}, {"confirm_tenant": "other"}, {"confirm_tenant": "TEST"}):
            assert (await c.post(url, json=body(detail, **typed), headers=H)).status_code == 422
        assert scenario.called() is None and scenario.audit() == []
        ok = await c.post(url, json=body(detail, confirm_tenant="test"), headers=H)
        assert ok.status_code == 200 and ok.json()["ok"]


async def test_hashes_that_do_not_match_what_is_there_now_change_nothing(scenario):  # noqa: F811
    async with client_for(scenario) as c:
        _, detail = await scanned(c)
        url = f"/api/findings/{detail['id']}/remediate"
        wrong_repo = await c.post(url, json={**body(detail), "repo_hash": "0" * 64}, headers=H)
        wrong_live = await c.post(url, json={**body(detail), "live_hash": "0" * 64}, headers=H)
        assert wrong_repo.status_code == 409 and wrong_live.status_code == 409
        assert scenario.called() is None and scenario.audit() == []


async def test_the_body_accepts_only_the_documented_fields(scenario):  # noqa: F811
    async with client_for(scenario) as c:
        _, detail = await scanned(c)
        sneaky = {**body(detail), "action": "create", "item_id": "x", "argv": ["--all"]}
        done = await c.post(f"/api/findings/{detail['id']}/remediate", json=sneaky, headers=H)
        assert done.status_code == 422 and scenario.called() is None


async def test_scans_and_changes_do_not_overlap(scenario):  # noqa: F811
    async with client_for(scenario) as c:
        _, detail = await scanned(c)
        scenario.remediator._running.add("test")  # a change is in flight
        assert (await c.post("/api/tenants/test/scans", headers=H)).status_code == 409
        assert "Another change" in (await c.get(f"/api/findings/{detail['id']}")).json()["remediation"]["reason"]
        done = await c.post(f"/api/findings/{detail['id']}/remediate", json=body(detail), headers=H)
        assert done.status_code == 409 and scenario.called() is None


async def test_a_failed_push_is_reported_with_its_output(scenario):  # noqa: F811
    scenario.mode("fail")
    async with client_for(scenario) as c:
        _, detail = await scanned(c)
        done = await c.post(f"/api/findings/{detail['id']}/remediate", json=body(detail), headers=H)
        assert done.status_code == 200
        assert not done.json()["ok"] and done.json()["exit_code"] == 3 and "boom" in done.json()["output"]
        assert done.json()["ran"] and done.json()["rescan_id"] is not None  # the tenant may have changed: check it
        assert scenario.audit()[0].status == "failed"


async def test_an_unreadable_write_token_is_reported_plainly_and_starts_no_scan(scenario, monkeypatch):  # noqa: F811
    async with client_for(scenario) as c:
        _, detail = await scanned(c)
        monkeypatch.delenv("STRAYCTL_TEST_WRITE_TOKEN")
        done = await c.post(f"/api/findings/{detail['id']}/remediate", json=body(detail), headers=H)

        result = done.json()
        assert done.status_code == 200 and not result["ok"] and not result["ran"]
        assert "nothing was sent" in result["output"] and "STRAYCTL_TEST_WRITE_TOKEN" in result["output"]
        assert result["rescan_id"] is None and (await c.get("/api/tenants/test/scans")).json()["total"] == 1
        assert scenario.called() is None and scenario.audit()[0].status == "failed"


async def test_a_prompt_write_token_is_refused_with_the_reason_shown(scenario):  # noqa: F811
    scenario.tenant.iructl.token_ref = "prompt:iructl API token"
    async with client_for(scenario) as c:
        _, detail = await scanned(c)
        assert "prompt:" in detail["remediation"]["reason"] and not detail["remediation"]["eligible"]
        done = await c.post(f"/api/findings/{detail['id']}/remediate", json=body(detail), headers=H)
        assert done.status_code == 409 and scenario.called() is None and scenario.audit() == []


async def test_unknown_finding_and_history_of_unknown_tenant_are_404(scenario):  # noqa: F811
    async with client_for(scenario) as c:
        assert (await c.post("/api/findings/9999/remediate", json={}, headers=H)).status_code == 404
        assert (await c.get("/api/tenants/nope/remediations")).status_code == 404


async def test_after_a_push_the_rescan_sees_a_clean_repo_at_the_new_commit(scenario):  # noqa: F811
    import subprocess

    scenario.mode("stamp")
    async with client_for(scenario) as c:
        _, detail = await scanned(c)
        done = await c.post(f"/api/findings/{detail['id']}/remediate", json=body(detail), headers=H)
        result = done.json()
        assert result["ok"] and "recorded iructl's sync" in result["output"]

        rescan = await wait_done(c, result["rescan_id"])
        head = subprocess.run(
            ["git", "-C", str(scenario.repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        assert rescan["status"] == "completed" and rescan["repo_dirty"] is False
        assert rescan["repo_commit"] == head and rescan["repo_commit"] != detail["repo_commit"]
