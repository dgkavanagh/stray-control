"""Direct-mode remediation runner: validation, confirm-by-hash gates, audit log, and the iructl subprocess boundary.

Nothing here touches a tenant: iructl is replaced by a stub script that records how it was called, and the live
side is the in-process fake Iru MCP server.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from iructl.repository import CustomProfile

from stray_control.config import ApprovalMode, GithubConfig, IructlConfig, ResourceType
from stray_control.drift.models import Action
from stray_control.remediation import runner
from stray_control.remediation.runner import (
    DEFAULT_COMMAND,
    RemediationRefused,
    RemediationRequest,
    Remediator,
    build_argv,
)
from stray_control.remediation.validate import InvalidRemediationInput, canonical_item_id, member_directory
from stray_control.scan import scan_tenant
from stray_control.store.db import Store

from .conftest import WIFI_ID, fake_iru_mcp, mobileconfig, write_repo

TOKEN = "tok-WRITE-0123456789abcdef"
MCP_KEY_ENV = "STRAYCTL_TEST_MCP_KEY"

STUB = textwrap.dedent(
    """
    import json, os, sys, time
    from pathlib import Path

    here = Path(__file__).parent
    mode = (here / "mode").read_text().strip() if (here / "mode").exists() else "ok"
    (here / "record.json").write_text(json.dumps({
        "argv": sys.argv[1:], "env": dict(os.environ), "cwd": os.getcwd(),
        "stdin": sys.stdin.read(),
    }))
    if mode == "echo-token":
        print("auth failed for token", os.environ["IRUCTL_TOKEN"])
    elif mode == "fail":
        print("boom"); sys.exit(3)
    elif mode == "sleep":
        time.sleep(30)
    elif mode == "dirty":
        Path(os.getcwd(), "stray.txt").write_text("x")
    elif mode in ("stamp", "stamp-fail"):
        # what iructl does after a push: write the tenant's new updated_at into the item's info file
        for info in Path(os.getcwd(), "profiles").glob("*/info.*"):
            text = info.read_text()
            pushed = [a[len("--id=") :] for a in sys.argv if a.startswith("--id=")]
            if pushed and pushed[0] in text and "2026-11-01T10:00:00Z" in text:
                info.write_text(text.replace("2026-11-01T10:00:00Z", "2026-12-09T11:56:54Z"))
        print("pushed")
        sys.exit(3 if mode == "stamp-fail" else 0)
    else:
        print("pushed")
    """
)


class Scenario:
    """A committed repo, a live tenant whose Wi-Fi profile has drifted, and a stub iructl."""

    def __init__(self, tmp_path: Path, live: dict, make_settings, monkeypatch) -> None:
        monkeypatch.setenv("STRAYCTL_TEST_WRITE_TOKEN", TOKEN)
        monkeypatch.setenv(MCP_KEY_ENV, "sk_live:must-not-reach-iructl")
        self.live = live
        self.repo = write_repo(tmp_path / "repo", live)
        for key, value in (("user.name", "Test User"), ("user.email", "test@example.invalid")):
            subprocess.run(["git", "-C", str(self.repo), "config", key, value], check=True)
        self.settings, self.tenant = make_settings(self.repo)
        self.tenant.iructl = IructlConfig(
            tenant_url="https://t.api.iru.com", token_ref="env:STRAYCTL_TEST_WRITE_TOKEN", enabled=True
        )
        self.stub_dir = tmp_path / "stub"
        self.stub_dir.mkdir()
        (self.stub_dir / "iructl_stub.py").write_text(STUB)
        self.command = (sys.executable, str(self.stub_dir / "iructl_stub.py"))
        self.store = Store(f"sqlite:///{tmp_path / 'audit.db'}")
        self.remediator = Remediator(self.settings, self.store, command=self.command, server=fake_iru_mcp(live))
        live["profiles"][0]["profile"] = mobileconfig("Guest", WIFI_ID)  # drift introduced in the console

    def mode(self, value: str) -> None:
        (self.stub_dir / "mode").write_text(value)

    def called(self) -> dict | None:
        record = self.stub_dir / "record.json"
        return json.loads(record.read_text()) if record.exists() else None

    async def finding(self, key: str = f"profile:{WIFI_ID}"):
        result = await scan_tenant(self.settings, self.tenant, server=fake_iru_mcp(self.live))
        found = {f.key: f for f in result.findings}[key]
        return found, result

    async def request(self, key: str = f"profile:{WIFI_ID}", **override) -> RemediationRequest:
        found, result = await self.finding(key)
        fields = dict(
            resource_type=found.resource_type, action=found.action, item_id=found.item_id,
            repo_hash=found.repo_hash, live_hash=found.live_hash, repo_commit=result.repo_commit, principal="local",
        )  # fmt: skip
        return RemediationRequest(**{**fields, **override})

    def audit(self):
        return self.store.list_remediations(self.tenant.name)


@pytest.fixture
def scenario(tmp_path, live, make_settings, monkeypatch) -> Scenario:
    return Scenario(tmp_path, live, make_settings, monkeypatch)


# --- validation -----------------------------------------------------------------------------------------------


def test_canonical_item_id_accepts_only_canonical_lowercase_uuids():
    assert canonical_item_id(WIFI_ID) == WIFI_ID


@pytest.mark.parametrize(
    "bad",
    [
        "--all", "--clean", "-" + WIFI_ID, "../x", "", " " + WIFI_ID, WIFI_ID + "\n", WIFI_ID + "\x00",
        WIFI_ID.upper(), WIFI_ID.replace("-", ""), "{" + WIFI_ID + "}", "urn:uuid:" + WIFI_ID, "all", None, 7,
    ],
)  # fmt: skip
def test_canonical_item_id_rejects_everything_else(bad):
    with pytest.raises(InvalidRemediationInput):
        canonical_item_id(bad)


def _profile_member(repo: Path) -> CustomProfile:
    from stray_control.repo.reader import RepoReader

    return next(iter(RepoReader(repo).snapshot([ResourceType.PROFILE]).members[ResourceType.PROFILE].values()))


def test_member_directory_is_resolved_and_inside_the_type_folder(scenario):
    member = _profile_member(scenario.repo)
    folder = member_directory(scenario.repo.resolve(), member, CustomProfile.directory_name)
    assert folder.is_absolute() and folder.is_dir() and not folder.name.startswith("-")
    assert folder.is_relative_to(scenario.repo.resolve() / CustomProfile.directory_name)


def test_member_directory_refuses_a_symlinked_folder(scenario, tmp_path):
    member = _profile_member(scenario.repo)
    folder = member.info_path.parent
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "info.yaml").write_text("x")
    for child in folder.iterdir():
        child.unlink()
    folder.rmdir()
    folder.symlink_to(outside, target_is_directory=True)
    with pytest.raises(InvalidRemediationInput):
        member_directory(scenario.repo.resolve(), member, CustomProfile.directory_name)


def test_member_directory_refuses_a_symlink_leaving_the_repo(scenario, tmp_path):
    member = _profile_member(scenario.repo)
    secret = tmp_path / "secret.txt"
    secret.write_text("s")
    (member.info_path.parent / "leak").symlink_to(secret)
    with pytest.raises(InvalidRemediationInput):
        member_directory(scenario.repo.resolve(), member, CustomProfile.directory_name)


def test_iructl_tenant_url_must_be_an_iru_host():
    for bad in ("http://t.api.iru.com", "https://attacker.example", "https://iru.com.evil.example"):
        with pytest.raises(ValueError):
            IructlConfig(tenant_url=bad, token_ref="env:X")
    assert IructlConfig(tenant_url="https://t.api.iru.com", token_ref="env:X").enabled is False


# --- the subprocess boundary ----------------------------------------------------------------------------------


async def test_push_runs_iructl_with_a_fixed_argv_and_a_minimal_environment(scenario):
    outcome = await scenario.remediator.remediate(scenario.tenant, await scenario.request())

    assert outcome.ok and outcome.exit_code == 0 and "pushed" in outcome.output and outcome.ran
    call = scenario.called()
    assert call is not None
    root = str(scenario.repo.resolve())
    assert call["argv"] == [
        f"--repo={root}", "--no-git", "--log=-", "profile", "push",
        "--tenant-url=https://t.api.iru.com", "--force", f"--id={WIFI_ID}",
    ]  # fmt: skip
    assert TOKEN not in json.dumps(call["argv"])
    assert call["env"]["IRUCTL_TOKEN"] == TOKEN
    assert call["env"]["IRUCTL_TENANT"] == "https://t.api.iru.com"
    assert (call["env"]["IRUCTL_PREVIEW"], call["env"]["IRUCTL_GIT_ENABLED"]) == ("false", "false")
    ours = {"PATH", "HOME", "LANG", "PYTHONIOENCODING", "IRUCTL_TOKEN", "IRUCTL_TENANT"}
    ours |= {"IRUCTL_PREVIEW", "IRUCTL_GIT_ENABLED"}
    interpreter = {"__CF_USER_TEXT_ENCODING", "LC_CTYPE", "VIRTUAL_ENV"}  # added by macOS and CPython themselves
    assert set(call["env"]) <= ours | interpreter
    assert "sk_live" not in json.dumps(call["env"])
    assert call["cwd"] == root
    assert call["stdin"] == ""
    assert not Path(call["env"]["HOME"]).exists()  # the private HOME is removed afterwards


async def test_create_pushes_the_item_folder_without_force(scenario):
    scenario.live["profiles"] = [p for p in scenario.live["profiles"] if p["id"] != WIFI_ID]
    request = await scenario.request(f"profile:{WIFI_ID}")
    assert request.action is Action.CREATE

    await scenario.remediator.remediate(scenario.tenant, request)

    argv = scenario.called()["argv"]
    assert "--force" not in argv and not any(a.startswith("--id") for a in argv)
    path = next(a for a in argv if a.startswith("--path="))[len("--path=") :]
    base = scenario.repo.resolve() / CustomProfile.directory_name
    assert Path(path).is_absolute() and Path(path).is_relative_to(base)


def test_build_argv_can_never_select_everything_or_delete(scenario):
    member = _profile_member(scenario.repo)
    folder = member.info_path.parent
    for action in (Action.PUSH, Action.CREATE):
        request = RemediationRequest(ResourceType.PROFILE, action, WIFI_ID, "h", "h", "c", "local")
        argv = build_argv(DEFAULT_COMMAND, scenario.tenant, scenario.repo, request, folder)
        assert not {"--all", "--clean"} & set(argv)
        assert all(
            a.startswith("--") or a in (*DEFAULT_COMMAND, "profile", "push") for a in argv[len(DEFAULT_COMMAND) :]
        )


def test_real_iructl_accepts_the_option_spelling(scenario):
    """The stub cannot tell us the flags are spelled right; the real parser can (``--help`` after them is harmless)."""
    result = subprocess.run(
        [*DEFAULT_COMMAND, f"--repo={scenario.repo}", "--no-git", "--log=-", "profile", "push",
         "--tenant-url=https://t.api.iru.com", "--force", f"--id={WIFI_ID}", "--help"],
        capture_output=True, text=True, timeout=60, env={"PATH": "/usr/bin:/bin", "HOME": str(scenario.stub_dir)},
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr


# --- gates: each refuses without spawning anything and without an audit row ------------------------------------


async def assert_refused(scenario, request, match, *, conflict=None):
    with pytest.raises(RemediationRefused, match=match) as caught:
        await scenario.remediator.remediate(scenario.tenant, request)
    if conflict is not None:
        assert caught.value.conflict is conflict
    assert scenario.called() is None
    assert scenario.audit() == []


async def test_refuses_when_remediation_is_not_enabled(scenario):
    scenario.tenant.iructl.enabled = False
    await assert_refused(scenario, await scenario.request(), "not enabled")


async def test_refuses_pull_request_tenants(scenario):
    scenario.tenant.github = GithubConfig(repository="o/r", token_ref="env:X")
    scenario.tenant.approval = ApprovalMode.PULL_REQUEST
    await assert_refused(scenario, await scenario.request(), "pull-request")


async def test_refuses_a_write_token_that_would_have_to_be_typed(scenario):
    scenario.tenant.iructl.token_ref = "prompt:iructl API token"
    await assert_refused(scenario, await scenario.request(), "prompt:")


@pytest.mark.parametrize("action", [Action.ASSIGN, Action.IMPORT, Action.NONE])
async def test_refuses_actions_that_are_not_automatic(scenario, action):
    await assert_refused(scenario, await scenario.request(action=action), "cannot be run automatically")


@pytest.mark.parametrize("bad", ["--all", "../x", WIFI_ID.upper(), ""])
async def test_refuses_a_bad_item_id(scenario, bad):
    await assert_refused(scenario, await scenario.request(item_id=bad), "item id")


async def test_refuses_a_dirty_repository(scenario):
    request = await scenario.request()
    (scenario.repo / "scratch.txt").write_text("untracked")
    await assert_refused(scenario, request, "uncommitted", conflict=True)


async def test_refuses_when_the_repository_moved(scenario):
    request = await scenario.request()
    subprocess.run(
        ["git", "-C", str(scenario.repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "commit", "--allow-empty", "-qm", "later"],
        check=True,
    )  # fmt: skip
    await assert_refused(scenario, request, "moved since the scan", conflict=True)


async def test_refuses_when_the_repo_hash_differs(scenario):
    await assert_refused(
        scenario, await scenario.request(repo_hash="0" * 64), "repository version changed", conflict=True
    )


async def test_refuses_when_the_tenant_changed_after_the_user_looked(scenario):
    request = await scenario.request()
    scenario.live["profiles"][0]["profile"] = mobileconfig("Changed again", WIFI_ID)
    await assert_refused(scenario, request, "tenant version changed", conflict=True)


async def test_refuses_a_push_for_an_item_deleted_in_the_tenant(scenario):
    request = await scenario.request()
    scenario.live["profiles"] = [p for p in scenario.live["profiles"] if p["id"] != WIFI_ID]
    await assert_refused(scenario, request, "no longer exists", conflict=True)


async def test_refuses_a_create_for_an_item_that_appeared_in_the_tenant(scenario):
    request = await scenario.request(action=Action.CREATE, live_hash=None)
    await assert_refused(scenario, request, "now exists", conflict=True)


async def test_refuses_an_item_that_is_not_in_the_repository(scenario):
    other = "99999999-0000-4000-8000-000000000009"
    await assert_refused(scenario, await scenario.request(item_id=other), "not in the repository", conflict=True)


async def test_refuses_a_second_remediation_of_the_same_tenant(scenario):
    scenario.remediator._running.add(scenario.tenant.name)
    await assert_refused(scenario, await scenario.request(), "already running", conflict=True)


async def test_an_unreadable_tenant_is_a_refusal_not_a_push(scenario):
    request = await scenario.request()
    scenario.live["_fail"] = {"get-library-custom-profiles": 500}
    await assert_refused(scenario, request, "could not be read")


# --- audit and failure handling -------------------------------------------------------------------------------


async def test_a_successful_push_is_audited(scenario):
    request = await scenario.request(principal="local")
    outcome = await scenario.remediator.remediate(scenario.tenant, request)

    (row,) = scenario.audit()
    assert row.id == outcome.record_id and row.status == "succeeded" and row.exit_code == 0
    assert (row.tenant, row.principal, row.item_id, row.action) == ("test", "local", WIFI_ID, "push")
    assert row.repo_commit == request.repo_commit and row.repo_hash == request.repo_hash
    assert row.live_hash == request.live_hash and row.finished_at is not None
    assert TOKEN not in json.dumps(row.argv)


async def test_the_token_is_redacted_from_output_and_audit(scenario):
    scenario.mode("echo-token")
    outcome = await scenario.remediator.remediate(scenario.tenant, await scenario.request())

    assert TOKEN not in outcome.output and "[token]" in outcome.output
    (row,) = scenario.audit()
    assert TOKEN not in (row.output or "") and TOKEN not in json.dumps(row.argv)


async def test_a_failing_iructl_is_audited_with_its_exit_code(scenario):
    scenario.mode("fail")
    outcome = await scenario.remediator.remediate(scenario.tenant, await scenario.request())

    assert not outcome.ok and outcome.exit_code == 3 and outcome.ran
    (row,) = scenario.audit()
    assert row.status == "failed" and row.exit_code == 3 and "boom" in (row.output or "")


async def test_an_unresolvable_token_is_audited_and_nothing_runs(scenario, monkeypatch):
    monkeypatch.delenv("STRAYCTL_TEST_WRITE_TOKEN")
    outcome = await scenario.remediator.remediate(scenario.tenant, await scenario.request())

    assert not outcome.ok and not outcome.ran and scenario.called() is None
    assert "nothing was sent to the tenant" in outcome.output
    (row,) = scenario.audit()
    assert row.status == "failed" and "STRAYCTL_TEST_WRITE_TOKEN" in (row.output or "")
    assert "nothing was sent" in (row.output or "")


async def test_a_hung_iructl_is_stopped_and_recorded(scenario, monkeypatch):
    monkeypatch.setattr(runner, "TIMEOUT_SECONDS", 1)
    scenario.mode("sleep")
    outcome = await scenario.remediator.remediate(scenario.tenant, await scenario.request())

    assert not outcome.ok and outcome.exit_code is None and "did not finish" in outcome.output
    assert scenario.audit()[0].status == "failed"


async def test_output_is_sanitised_for_terminals(scenario):
    assert "\x1b" not in runner.clean_output("a\x1b[2Jb", "")
    assert len(runner.clean_output("x" * 100_000, "")) < 5000


def git_out(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


async def test_the_sync_record_iructl_leaves_is_committed_and_nothing_else(scenario):
    scenario.mode("stamp")
    before = git_out(scenario.repo, "rev-parse", "HEAD").strip()
    request = await scenario.request()

    outcome = await scenario.remediator.remediate(scenario.tenant, request)

    assert outcome.ok and "recorded iructl's sync of this item as commit" in outcome.output
    assert git_out(scenario.repo, "status", "--porcelain") == ""  # clean again: the next push is not blocked
    assert git_out(scenario.repo, "rev-parse", "HEAD").strip() != before
    assert git_out(scenario.repo, "rev-list", "--count", f"{before}..HEAD").strip() == "1"
    assert git_out(scenario.repo, "log", "-1", "--format=%s").strip() == (
        f"strayctl: record iructl sync for profile {WIFI_ID}"
    )
    assert git_out(scenario.repo, "log", "-1", "--format=%an <%ae>").strip() == "Test User <test@example.invalid>"
    changed = git_out(scenario.repo, "show", "--name-only", "--format=").splitlines()
    assert len(changed) == 1 and changed[0].startswith("profiles/") and "info." in changed[0]
    assert "commit" in (scenario.audit()[0].output or "")


async def test_nothing_is_committed_when_other_files_changed_too(scenario):
    scenario.mode("dirty")
    before = git_out(scenario.repo, "rev-parse", "HEAD").strip()

    outcome = await scenario.remediator.remediate(scenario.tenant, await scenario.request())

    assert outcome.ok and "nothing was committed" in outcome.output and "stray.txt" in outcome.output
    assert git_out(scenario.repo, "rev-parse", "HEAD").strip() == before
    assert "stray.txt" in git_out(scenario.repo, "status", "--porcelain")


async def test_a_failed_push_never_commits(scenario):
    scenario.mode("stamp-fail")
    before = git_out(scenario.repo, "rev-parse", "HEAD").strip()

    outcome = await scenario.remediator.remediate(scenario.tenant, await scenario.request())

    assert not outcome.ok and "left uncommitted" in outcome.output
    assert git_out(scenario.repo, "rev-parse", "HEAD").strip() == before
    assert git_out(scenario.repo, "status", "--porcelain") != ""


async def test_without_a_git_identity_the_push_stands_and_the_user_is_told(scenario, monkeypatch, tmp_path):
    for key in ("user.name", "user.email"):
        subprocess.run(["git", "-C", str(scenario.repo), "config", "--unset", key], check=True)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    scenario.mode("stamp")
    before = git_out(scenario.repo, "rev-parse", "HEAD").strip()

    outcome = await scenario.remediator.remediate(scenario.tenant, await scenario.request())

    assert outcome.ok and "user.name is not set" in outcome.output and "Commit it yourself" in outcome.output
    assert git_out(scenario.repo, "rev-parse", "HEAD").strip() == before
    assert scenario.audit()[0].status == "succeeded"


async def test_repository_hooks_and_signing_cannot_interfere_with_the_record(scenario):
    hook = scenario.repo / ".git" / "hooks" / "pre-commit"
    marker = scenario.repo.parent / "hook-ran"
    hook.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n")
    hook.chmod(0o755)
    subprocess.run(["git", "-C", str(scenario.repo), "config", "commit.gpgsign", "true"], check=True)
    scenario.mode("stamp")

    outcome = await scenario.remediator.remediate(scenario.tenant, await scenario.request())

    assert outcome.ok and "recorded iructl's sync" in outcome.output
    assert not marker.exists()  # the hook never ran


async def test_a_push_that_changes_nothing_commits_nothing(scenario):
    before = git_out(scenario.repo, "rev-parse", "HEAD").strip()
    outcome = await scenario.remediator.remediate(scenario.tenant, await scenario.request())
    assert outcome.ok and "[repository" not in outcome.output
    assert git_out(scenario.repo, "rev-parse", "HEAD").strip() == before


def test_a_remediation_left_started_is_marked_failed_on_restart(scenario):
    from stray_control.store.models import RemediationRecord

    scenario.store.start_remediation(
        RemediationRecord(tenant="test", principal="local", resource_type="profile", item_id=WIFI_ID, action="push")
    )
    assert scenario.store.fail_interrupted_remediations() == 1
    assert "Interrupted" in (scenario.audit()[0].output or "")


# --- structural guards ----------------------------------------------------------------------------------------


def test_only_the_runner_reads_the_write_token():
    """The write token is resolved in one place, after the gates. Anything else touching it is a regression."""
    src = Path(__file__).resolve().parents[1] / "src" / "stray_control"
    users = {p.relative_to(src).as_posix() for p in src.rglob("*.py") if "iructl.token_ref" in p.read_text()}
    assert users == {"remediation/runner.py"}


def test_the_mcp_client_never_sees_the_write_credentials():
    src = Path(__file__).resolve().parents[1] / "src" / "stray_control" / "live"
    assert not [p.name for p in src.rglob("*.py") if "IructlConfig" in p.read_text() or "iructl.token" in p.read_text()]
