from __future__ import annotations

import json

import httpx
import pytest
import yaml
from mcp.types import Tool, ToolAnnotations

from stray_control.config import SecretRefError, resolve_secret
from stray_control.discover import discover
from stray_control.live.mcp_client import LiveClient, McpToolError, assess_tool
from stray_control.live.tool_map import ToolMap, ToolSpec, dig

from .conftest import baseline_live, fake_iru_mcp, write_repo


def tool(name: str, **ann) -> Tool:
    return Tool(name=name, input_schema={"type": "object"}, annotations=ToolAnnotations(**ann) if ann else None)


@pytest.mark.parametrize(
    ("name", "writes"),
    [
        ("list_custom_profiles", False),
        ("get_device_details", False),
        ("get_device_address", False),  # 'address' is not 'add'
        ("list_settings", False),  # 'settings' is not 'set'
        ("list_assignments", False),
        ("delete_custom_profile", True),
        ("updateCustomScript", True),
        ("blueprint_assign_library_item", True),
        ("erase_device", True),
        ("lock_device", True),
        ("post_api_v1_devices_action", True),
    ],
)
def test_write_heuristic(name, writes):
    assert assess_tool(tool(name)).writes is writes


def test_annotations_override_name():
    assert assess_tool(tool("delete_thing", read_only_hint=True)).writes is False
    assert assess_tool(tool("list_things", destructive_hint=True)).writes is True
    assert assess_tool(tool("list_things", read_only_hint=False)).writes is True


def test_render_args_and_dig():
    spec = ToolSpec(tool="t", args={"library_item_id": "{id}", "nested": {"bp": "{blueprint_id}"}, "fixed": 3})
    assert spec.render_args(id="x", blueprint_id="y") == {"library_item_id": "x", "nested": {"bp": "y"}, "fixed": 3}
    with pytest.raises(KeyError):
        spec.render_args()
    assert dig({"a": {"b": [{"c": 1}]}}, "a.b.0.c") == 1
    assert dig({"a": 1}, "") == {"a": 1}
    assert dig({"a": 1}, "x.y") is None


def test_resolve_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("SOME_KEY", "sk_live:abc")
    assert resolve_secret("env:SOME_KEY").get_secret_value() == "sk_live:abc"
    f = tmp_path / "s"
    f.write_text("tok\n")
    assert resolve_secret(f"file:{f}").get_secret_value() == "tok"
    with pytest.raises(SecretRefError):
        resolve_secret("env:DOES_NOT_EXIST_X")
    with pytest.raises(SecretRefError):
        resolve_secret("plaintext-token")
    # A mistyped reference is often the secret itself: it must never be quoted back.
    for typo in ("sk_live:CANARY123", "CANARY123", "env:sk_live:CANARY123", "nope:CANARY123"):
        with pytest.raises(SecretRefError) as raised:
            resolve_secret(typo)
        assert "CANARY123" not in str(raised.value)
    with pytest.raises(SecretRefError, match="env:NAME"):
        resolve_secret("sk_live:CANARY123")


def test_prompt_secret(monkeypatch):
    import getpass
    import sys

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(getpass, "getpass", lambda prompt: " sk_live:typed \n")
    assert resolve_secret("prompt:MCP key").get_secret_value() == "sk_live:typed"

    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    with pytest.raises(SecretRefError, match="interactive terminal"):
        resolve_secret("prompt:MCP key")


async def test_discover_drafts_tool_map(tmp_path, live):
    server = fake_iru_mcp(live, with_write_tool=True)
    summary = await discover(lambda tm: LiveClient(tm, server=server), tmp_path, sample="raw")

    assert summary["write_tools"] == ["delete-custom-profile"]
    assert "delete-custom-profile" not in summary["sampled"]
    assert "get-library-custom-profiles" in summary["sampled"]
    assert "get-blueprints-list-library-items" not in summary["sampled"]  # needs an argument
    tools = json.loads((tmp_path / "tools.json").read_text())
    assert {t["name"] for t in tools} >= {"get-library-custom-profiles", "delete-custom-profile"}
    sample = json.loads((tmp_path / "samples" / "get-library-custom-profiles.json").read_text())
    assert sample["invocation"]["response"]["count"] == 2  # raw mode keeps the Iru envelope

    draft = yaml.safe_load((tmp_path / "mcp_tool_map.draft.yaml").read_text())["operations"]
    assert draft["list_profiles"]["tool"] == "get-library-custom-profiles"
    assert draft["list_profiles"]["pagination"] == {"style": "page", "param": "page", "size_param": None, "size": 300}
    assert draft["list_blueprints"]["tool"] == "get-blueprints"  # not get-blueprint-routing
    assert draft["list_blueprints"]["pagination"] == {"style": "token", "param": "next_token"}
    envelope = yaml.safe_load((tmp_path / "mcp_tool_map.draft.yaml").read_text())["envelope"]
    assert envelope["data"] == "invocation.response" and envelope["next_token"] == "invocation.next_token"
    assert draft["list_blueprint_library_items"]["args"] == {"blueprint_id": "{blueprint_id}"}
    assert draft["get_profile"] == {
        "tool": "get-library-custom-profile",
        "results": "",
        "args": {"library_item_id": "{id}"},
    }
    assert draft["get_script"]["tool"] == "get-library-custom-script"
    assert draft["list_blueprint_library_items"]["tool"] == "get-blueprints-list-library-items"
    assert summary["unmapped"] == []
    assert "get-library-custom-profile" not in summary["sampled"]  # needs an argument


async def test_discover_shape_mode_writes_no_values(tmp_path, live):
    secret_ssid = "CorpSecretSSID-9f2"
    live["profiles"][0]["profile"] = live["profiles"][0]["profile"].replace("Corp", secret_ssid)
    live["scripts"][0]["script"] = "#!/bin/zsh\nexport API_TOKEN=hunter2-very-secret\n"
    server = fake_iru_mcp(live, with_write_tool=True)

    summary = await discover(lambda tm: LiveClient(tm, server=server), tmp_path, sample="shape")

    assert summary["sample_mode"] == "shape" and "get-library-custom-profiles" in summary["sampled"]
    everything = "".join(p.read_text() for p in tmp_path.rglob("*") if p.is_file())
    for value in (
        secret_ssid,
        "hunter2",
        "Corp Wi-Fi",
        "FileVault",
        "Set Timezone",
        "Mac Standard",
        "aaaaaaaa-0000-4000-8000-000000000001",
        "example.invalid",
    ):
        assert value not in everything, value
    shape = json.loads((tmp_path / "samples" / "get-library-custom-profiles.json").read_text())["invocation"]
    assert shape["outcome"] == "<text len=7>" and shape["properties"]["status_code"] == "<int>"
    shape = shape["response"]
    row = shape["results"]["<items>"][0]
    assert shape["count"] == "<int>" and shape["results"]["<list len>"] == 2 and shape["next"] is None
    assert row["profile"].startswith("<xml/plist len=") and row["id"].startswith("<uuid")
    assert row["active"] == "<bool>" and row["name"] == "<text len=10>"
    script = json.loads((tmp_path / "samples" / "get-library-custom-scripts.json").read_text())
    assert script["invocation"]["response"]["results"]["<items>"][0]["script"].startswith("<script len=")


def test_redact_shape_hides_data_like_keys():
    from stray_control.discover import redact_shape

    shaped = redact_shape(
        {"aaaaaaaa-0000-4000-8000-000000000001": [1], "Jane Doe": "x", "jane@corp.com": True, "ok_key": 1.5}
    )
    assert list(shaped) == ["<key 0>", "<key 1>", "<key 2>", "ok_key"]
    assert shaped["ok_key"] == "<float>"


def _mock_http(status: int, body: str, seen: list):
    import httpx2

    def handler(request):
        seen.append(dict(request.headers))
        return httpx2.Response(status, text=body, headers={"content-type": "text/plain"})

    return httpx2.MockTransport(handler)


@pytest.mark.parametrize(
    ("status", "expect"),
    [(401, "credentials were rejected"), (403, "sk_live:' prefix"), (429, "rate limit"), (502, "server error")],
)
async def test_http_failures_are_explained(monkeypatch, status, expect):
    from stray_control.config import McpConfig
    from stray_control.live.mcp_client import McpConnectionError
    from stray_control.live.tool_map import ToolMap

    monkeypatch.setenv("T_KEY", "sk_live:supersecret")
    seen: list = []
    cfg = McpConfig(
        url="https://acme.connect.eu.iru.com/mcp-server/connector/kandji/tools",
        profile_id=" prof ",
        api_key_ref="env:T_KEY",
    )
    client = LiveClient(
        ToolMap(operations={}), config=cfg, http_transport=_mock_http(status, "Invalid key sk_live:supersecret", seen)
    )

    with pytest.raises(McpConnectionError) as info:
        async with client:
            pass

    message = str(info.value)
    assert f"HTTP {status}" in message and expect in message
    assert "supersecret" not in message and "<redacted>" in message
    assert seen[0]["x-api-key"] == "sk_live:supersecret" and seen[0]["x-mcp-profile"] == "prof"


async def test_pagination_errors_if_server_ignores_page_param():
    from mcp.server.mcpserver import MCPServer

    from stray_control.live.tool_map import Operation, ToolMap

    server = MCPServer("stuck")
    calls = []

    @server.tool(name="get-library-custom-profiles", annotations=ToolAnnotations(read_only_hint=True))
    def stuck(page: int = 1) -> dict:
        calls.append(page)
        return {"next": "https://example.invalid/?page=2", "results": [{"id": "a"}, {"id": "b"}]}

    tm = ToolMap.model_validate(
        {
            "operations": {
                "list_profiles": {
                    "tool": "get-library-custom-profiles",
                    "results": "results",
                    "pagination": {"style": "page", "param": "page", "size_param": None},
                }
            }
        }
    )
    async with LiveClient(tm, server=server) as client:
        with pytest.raises(McpToolError, match="same page twice"):
            await client.list(Operation.LIST_PROFILES)
    assert calls == [1, 2]


async def test_client_refuses_unmapped_and_write_tools(live):
    from stray_control.live.mcp_client import ReadOnlyViolation
    from stray_control.live.tool_map import ToolMap

    server = fake_iru_mcp(live, with_write_tool=True)
    tm = ToolMap.model_validate({"operations": {"list_blueprints": {"tool": "get-blueprints", "results": "results"}}})
    async with LiveClient(tm, server=server) as client:
        assert await client.call_raw("get-blueprints") is not None
        with pytest.raises(ReadOnlyViolation, match="not in the tool map"):
            await client.call_raw("get-blueprint-routing")  # read-only, but not allowlisted
        with pytest.raises(ReadOnlyViolation, match="not in the tool map"):
            await client.call_raw("delete-custom-profile", {"library_item_id": "x"})
        client.allow_unmapped = True  # discovery mode still never calls write tools
        with pytest.raises(ReadOnlyViolation, match="looks like a write tool"):
            await client.call_raw("delete-custom-profile", {"library_item_id": "x"})
    assert server.calls == ["get-blueprints"]


def test_legacy_block_setting_means_all():
    from stray_control.config import McpConfig

    cfg = McpConfig(url="https://x", profile_id="p", api_key_ref="env:X", readonly_enforcement="block")
    assert cfg.readonly_enforcement == "all"


@pytest.mark.parametrize(
    "argv",
    [
        ["--config", "CFG", "scan", "dev"],
        ["scan", "dev", "--config", "CFG"],
        ["scan", "--config", "CFG", "dev"],
    ],
)
def test_cli_config_before_or_after_subcommand(monkeypatch, tmp_path, argv):
    from stray_control import cli

    seen = {}
    monkeypatch.setattr(cli, "_cmd_scan", lambda args: seen.update(config=args.config, tenant=args.tenant) or 0)
    argv = [str(tmp_path / "o.yaml") if a == "CFG" else a for a in argv]
    assert cli.main(argv) == 0
    assert seen == {"config": tmp_path / "o.yaml", "tenant": "dev"}


def test_cli_missing_command_explains(capsys):
    from stray_control import cli

    assert cli.main(["--config", "strayctl.yaml"]) == 2
    assert "missing a command" in capsys.readouterr().err


def test_config_errors_are_explicit(tmp_path, monkeypatch, capsys):
    from pathlib import Path

    from stray_control import cli
    from stray_control.config import ConfigError, load_settings

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("STRAYCTL_CONFIG", raising=False)
    with pytest.raises(ConfigError, match="Config file not found"):
        load_settings(Path("nope.yaml"))
    bad = tmp_path / "bad.yaml"
    bad.write_text("tenants:\n  - name: Dev Tenant\n")
    with pytest.raises(ConfigError, match="invalid settings"):
        load_settings(bad)
    bad.write_text("tenants: [unclosed\n")
    with pytest.raises(ConfigError, match="not valid YAML"):
        load_settings(bad)
    empty = tmp_path / "empty.yaml"
    empty.write_text("tenants: []\n")
    with pytest.raises(ConfigError, match="Unknown tenant 'dev' in .*empty.yaml. Configured tenants: none"):
        load_settings(empty).tenant("dev")

    assert cli.main(["--config", "nope.yaml", "scan", "dev"]) == 2  # clean message, no traceback
    assert "Config file not found" in capsys.readouterr().err


def test_cli_diff_prints_changed_lines(tmp_path, live, make_settings, monkeypatch, capsys):

    from stray_control import cli, scan

    from .conftest import fake_iru_mcp, write_repo

    repo = write_repo(tmp_path / "repo", live)
    settings, tenant = make_settings(repo, preview=False)
    live["scripts"][0]["script"] += "echo console edit\n"
    original = scan.scan_tenant

    async def scan_with_fake(settings_, tenant_, **kw):
        return await original(settings_, tenant_, server=fake_iru_mcp(live), **kw)

    monkeypatch.setattr(cli, "load_settings", lambda path: settings)
    monkeypatch.setattr(scan, "scan_tenant", scan_with_fake)

    assert cli.main(["scan", "test", "--diff"]) == 1
    out = capsys.readouterr().out
    assert "content:audit: content differs" in out
    assert "+echo console edit" in out and "--- repo/audit" in out and "+++ live/audit" in out

    assert cli.main(["scan", "test"]) == 1  # without --diff no content is printed
    assert "echo console edit" not in capsys.readouterr().out


def test_resolve_onepassword(monkeypatch):
    import subprocess

    calls = []

    def fake_run(args, **kw):
        calls.append(args)
        if args[-1].endswith("/missing"):
            return subprocess.CompletedProcess(args, 1, "", "[ERROR] could not read secret\nisn't an item")
        return subprocess.CompletedProcess(args, 0, "sk_live:from-op\n", "")

    monkeypatch.setattr("shutil.which", lambda name: "/usr/local/bin/op")
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert resolve_secret("op://Vault/Iru dev/mcp key").get_secret_value() == "sk_live:from-op"
    assert calls[0] == ["/usr/local/bin/op", "read", "--no-newline", "op://Vault/Iru dev/mcp key"]
    with pytest.raises(SecretRefError, match="isn't an item"):
        resolve_secret("op://Vault/Item/missing")
    with pytest.raises(SecretRefError, match="op://<vault>/<item>/<field>"):
        resolve_secret("op://Vault/only-two")
    monkeypatch.setattr("shutil.which", lambda name: None)
    with pytest.raises(SecretRefError, match="1Password CLI"):
        resolve_secret("op://Vault/Item/field")


# --- terminal escapes (F-11) ----------------------------------------------------------------------------


def test_sanitize_makes_control_characters_visible():
    from stray_control.textsafe import sanitize

    assert sanitize("a\x1b]0;title\x07b\x1b[2Jc") == "a\\x1b]0;title\\x07b\\x1b[2Jc"
    assert sanitize("rtl‮evil⁩ \x85\x9b") == "rtl\\u202eevil\\u2069 \\x85\\x9b"
    assert sanitize("tab\tand\nnewline and ünïcode ✓") == "tab\tand\nnewline and ünïcode ✓"


def test_cli_output_never_contains_raw_escape_bytes(monkeypatch, capsys):
    from datetime import UTC, datetime

    from stray_control import cli
    from stray_control import scan as scan_module
    from stray_control.config import ResourceType
    from stray_control.drift.models import Action, FieldDiff, Finding, ScanResult, Status

    esc = "\x1b]0;PWNED\x07\x1b[2J"
    result = ScanResult(
        tenant="t", started_at=datetime.now(UTC), finished_at=datetime.now(UTC), repo_commit=None, repo_dirty=False,
        assignments_checked=False, mcp_calls=0, errors=[f"bad {esc}"],
        findings=[
            Finding(
                key="k", resource_type=ResourceType.SCRIPT, item_id=f"id{esc}", name=f"Corp{esc}",
                status=Status.DRIFTED, action=Action.PUSH, note=f"note{esc}",
                diffs=[
                    FieldDiff(
                        kind="content", path=f"p{esc}", changes=[f"c{esc}"], text_diff=f"@@ -1 +1 @@\n-ok\n+{esc}\n"
                    )
                ],
            )
        ],
    )  # fmt: skip

    async def fake_scan(*_a, **_k):
        return result

    class FakeSettings:
        def tenant(self, _name):
            return None

    monkeypatch.setattr(scan_module, "scan_tenant", fake_scan)
    monkeypatch.setattr(cli, "load_settings", lambda _p: FakeSettings())
    cli.main(["scan", "t", "--diff"])
    out = capsys.readouterr()
    assert "\x1b]" not in out.out + out.err and "\x1b[2J" not in out.out + out.err
    assert "PWNED" in out.out  # still shown, just inert
    cli.main(["scan", "t", "--json"])
    assert "\\u001b" in capsys.readouterr().out  # JSON stays machine-readable and escaped


async def test_server_error_text_is_sanitised():
    from stray_control.live.mcp_client import HttpFailure, LiveClient

    client = LiveClient(ToolMap(operations={}), server=object())
    request = httpx.Request("GET", "https://x.invalid/mcp")
    await client._record_http_failure(httpx.Response(500, text="boom \x1b[2J", request=request))
    assert "\x1b" not in client.http_failures[0].body and isinstance(client.http_failures[0], HttpFailure)


# --- file permissions and discovery paths (F-05, F-06) ---------------------------------------------------


def test_database_and_folder_are_private(tmp_path):
    import os
    import stat

    from stray_control.store.db import Store

    Store(f"sqlite:///{tmp_path}/new/dir/history.db")
    assert stat.S_IMODE(os.stat(tmp_path / "new/dir/history.db").st_mode) == 0o600
    assert stat.S_IMODE(os.stat(tmp_path / "new/dir").st_mode) == 0o700

    old = tmp_path / "old.db"
    old.write_bytes(b"")
    old.chmod(0o644)
    Store(f"sqlite:///{old}")
    assert stat.S_IMODE(os.stat(old).st_mode) == 0o600  # an existing world-readable file is tightened


def test_sample_file_names_cannot_escape_the_directory(tmp_path):
    from stray_control.discover import sample_path

    samples = tmp_path / "out" / "samples"
    samples.mkdir(parents=True)
    for name in ("../../victim", "/etc/cron.d/x", "..", ".hidden", "a/b", "", "get-library-custom-profiles"):
        assert sample_path(samples, name).resolve().parent == samples.resolve()
    assert sample_path(samples, "get-library-custom-profiles").name == "get-library-custom-profiles.json"


async def test_discover_output_is_private_and_stays_inside(tmp_path, live):
    import os
    import stat

    server = fake_iru_mcp(live)
    out = tmp_path / "discovery"
    await discover(lambda tm: LiveClient(tm, server=server), out, sample="raw")
    files = [p for p in out.rglob("*") if p.is_file()]
    assert files and all(stat.S_IMODE(os.stat(p).st_mode) == 0o600 for p in files)
    assert stat.S_IMODE(os.stat(out).st_mode) == 0o700


# --- repo symlinks (F-07) --------------------------------------------------------------------------------


def test_repo_reader_refuses_symlinks_that_leave_the_repo(tmp_path):
    from stray_control.config import ResourceType
    from stray_control.repo.reader import RepoReader

    repo = write_repo(tmp_path / "repo", baseline_live())
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("TOP-SECRET\n")
    assert RepoReader(repo).snapshot([ResourceType.SCRIPT]).errors == []  # clean repo loads

    script = next((repo / "scripts").rglob("*.zsh"))
    script.unlink()
    script.symlink_to(outside)
    snap = RepoReader(repo).snapshot([ResourceType.SCRIPT, ResourceType.PROFILE])
    assert ResourceType.SCRIPT not in snap.members and "symlink to outside" in snap.errors[0]
    assert "TOP-SECRET" not in str(snap.errors)
    assert ResourceType.PROFILE in snap.members  # other resource types are unaffected

    script.unlink()
    (repo / "scripts" / "linkdir").symlink_to(tmp_path)  # a directory link out of the repo is refused too
    assert "symlink to outside" in RepoReader(repo).snapshot([ResourceType.SCRIPT]).errors[0]


def test_repo_reader_allows_symlinks_inside_the_repo(tmp_path):
    from stray_control.config import ResourceType
    from stray_control.repo.reader import RepoReader

    repo = write_repo(tmp_path / "repo", baseline_live())
    script = next((repo / "scripts").rglob("*.zsh"))
    real = script.with_name("real.zsh")
    script.rename(real)
    script.symlink_to(real)
    snap = RepoReader(repo).snapshot([ResourceType.SCRIPT])
    assert snap.errors == [] and snap.members[ResourceType.SCRIPT]


# --- key destination, implicit config, shared rate budget (F-04, F-12) -------------------------------------


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://acme.connect.iru.com/mcp-server/connector/kandji/tools", True),
        ("https://acme.connect.eu.iru.com/mcp", True),
        ("https://acme.kandji.io/x", True),
        ("https://iru.com.evil.example/x", False),
        ("https://evil-iru.com/x", False),
        ("https://evil.example/acme.connect.iru.com", False),
        ("https://acme.connect.iru.com@evil.example/x", False),
        ("https://127.0.0.1/x", False),
    ],
)
def test_mcp_key_is_only_sent_to_iru_hosts(url, ok):
    from stray_control.config import ConfigError, McpConfig, check_mcp_destination

    cfg = McpConfig(url=url, profile_id="p", api_key_ref="env:X")
    if ok:
        check_mcp_destination(cfg)
    else:
        with pytest.raises(ConfigError, match="not an Iru host"):
            check_mcp_destination(cfg)
        check_mcp_destination(cfg.model_copy(update={"allow_custom_host": True}))


async def test_foreign_host_is_refused_before_the_secret_is_read(monkeypatch):
    from stray_control.config import ConfigError, McpConfig

    monkeypatch.setenv("T_KEY", "sk_live:CANARY")
    cfg = McpConfig(url="https://evil.example/mcp", profile_id="p", api_key_ref="env:T_KEY")
    seen: list = []
    client = LiveClient(ToolMap(operations={}), config=cfg, http_transport=_mock_http(200, "{}", seen))
    with pytest.raises(ConfigError):
        async with client:
            pass
    assert seen == [] and client._secret is None  # nothing was sent and the key was never resolved


def test_implicit_config_pickup_is_announced(tmp_path, monkeypatch, caplog):
    from stray_control.config import load_settings

    (tmp_path / "strayctl.yaml").write_text("tenants: []\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("STRAYCTL_CONFIG", raising=False)
    with caplog.at_level("WARNING"):
        load_settings()
    assert "found in the current folder" in caplog.text
    caplog.clear()
    with caplog.at_level("WARNING"):
        load_settings(tmp_path / "strayctl.yaml")
    assert caplog.text == ""


def test_rate_budget_is_shared_per_endpoint(monkeypatch):
    from stray_control.config import McpConfig
    from stray_control.live import mcp_client

    monkeypatch.setattr(mcp_client, "_LIMITERS", {})

    def client(url: str, per_hour: int = 1000) -> LiveClient:
        cfg = McpConfig(url=url, profile_id="p", api_key_ref="env:X")
        return LiveClient(ToolMap(operations={}), config=cfg, rate_per_hour=per_hour)

    first, second = client("https://a.connect.iru.com/mcp"), client("https://a.connect.iru.com/mcp", 500)
    assert first.limiter is second.limiter  # a new scan does not get a fresh burst
    assert first.limiter.rate == pytest.approx(500 / 3600)  # the smallest configured budget wins
    assert client("https://b.connect.iru.com/mcp").limiter is not first.limiter
    assert client("https://a.connect.iru.com/mcp", 5000).limiter.rate == pytest.approx(500 / 3600)  # never raised


async def test_scan_call_counts_stay_per_scan_with_a_shared_limiter(tmp_path, live, make_settings):
    from stray_control.scan import scan_tenant

    settings, tenant = make_settings(write_repo(tmp_path / "repo", live))
    first = await scan_tenant(settings, tenant, server=fake_iru_mcp(live))
    second = await scan_tenant(settings, tenant, server=fake_iru_mcp(live))
    assert first.mcp_calls == second.mcp_calls > 0


# --- dependencies (F-09) ------------------------------------------------------------------------------------


def test_every_directly_imported_package_is_declared():
    """Importing a package that only arrives transitively (as httpx2 once did) breaks when it stops doing so."""
    import ast
    import re
    import sys
    import tomllib
    from importlib.metadata import packages_distributions
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    declared = {re.split(r"[\[<>=~! ]", d, maxsplit=1)[0].lower().replace("_", "-") for d in project["dependencies"]}
    owners = packages_distributions()
    optional = {"keyring"}  # documented optional dependency, imported lazily
    missing = set()
    for file in (root / "src" / "stray_control").rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text())):
            names = (
                [a.name for a in node.names] if isinstance(node, ast.Import)
                else [node.module] if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module
                else []
            )  # fmt: skip
            for name in names:
                top = name.split(".")[0]
                if top in sys.stdlib_module_names or top in {"stray_control"} | optional:
                    continue
                dists = {d.lower().replace("_", "-") for d in owners.get(top, [top])}
                if not dists & declared:
                    missing.add(f"{top} (used in {file.name})")
    assert not missing, f"imported but not declared in pyproject dependencies: {sorted(missing)}"


# --- git hardening, config validation (F-08, F-15, F-21) ----------------------------------------------------


def test_repo_config_rejects_option_like_and_exotic_git_values():
    from pydantic import ValidationError

    from stray_control.config import RepoConfig

    for url in ("https://github.com/o/r.git", "ssh://git@host/o/r.git", "git@github.com:o/r.git"):
        assert RepoConfig(git_url=url).git_url == url
    for bad in ("--upload-pack=touch x", "-c core.x=y", "ext::sh -c id", "file:///etc", "/tmp/repo", "ftp://h/r",
                "https://h/r --x", "git@host:-x", "https://h/\nx"):  # fmt: skip
        with pytest.raises(ValidationError):
            RepoConfig(git_url=bad)
    for branch in ("-x", "--upload-pack=x", "a..b", "a/", "x.lock", "a b", ""):
        with pytest.raises(ValidationError):
            RepoConfig(path=".", branch=branch)
    assert RepoConfig(path=".", branch="release/2026.12-a").branch == "release/2026.12-a"
    for sub in ("../x", "/abs", "a/../../x"):
        with pytest.raises(ValidationError):
            RepoConfig(path=".", subdir=sub)
    assert RepoConfig(path=".", subdir="iru/config").subdir == "iru/config"


def test_clone_separates_the_url_from_options_and_uses_the_safe_env(tmp_path, monkeypatch):
    import subprocess

    from stray_control import scan as scan_module
    from stray_control.config import RepoConfig, Settings

    calls = []

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(scan_module.subprocess, "run", fake_run)
    tenant = type("T", (), {"name": "t", "repo": RepoConfig(git_url="https://example.invalid/o/r.git")})()
    scan_module.repo_root(Settings(data_dir=tmp_path / "data"), tenant)
    cmd, kw = calls[0]
    assert cmd[cmd.index("--single-branch") + 1] == "--" and cmd[-2] == "https://example.invalid/o/r.git"
    assert kw["env"]["GIT_ALLOW_PROTOCOL"] == "https:ssh" and kw["env"]["GIT_TERMINAL_PROMPT"] == "0"


def test_git_status_ignores_commands_named_in_the_repo_config(tmp_path):
    import subprocess

    from stray_control.repo.reader import git_state

    repo = write_repo(tmp_path / "repo", baseline_live())
    marker = tmp_path / "RAN"
    hook = tmp_path / "fsmonitor.sh"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    subprocess.run(["git", "-C", str(repo), "config", "core.fsmonitor", str(hook)], check=True)
    commit, _dirty = git_state(repo)
    assert commit and not marker.exists()


def test_scan_interval_setting_warns_that_it_does_nothing(caplog):
    from stray_control.config import Settings

    tenant = {
        "name": "t", "mcp": {"url": "https://t.connect.iru.com/m", "profile_id": "p", "api_key_ref": "env:X"},
        "iructl": {"tenant_url": "https://t.api.iru.com", "token_ref": "env:X"}, "repo": {"path": "."},
    }  # fmt: skip
    with caplog.at_level("WARNING"):
        Settings(tenants=[{**tenant, "scan_interval_minutes": 60}])
    assert "scan_interval_minutes has no effect" in caplog.text
    caplog.clear()
    with caplog.at_level("WARNING"):
        Settings(tenants=[tenant])
    assert caplog.text == ""


# --- key redaction, size and retention limits (F-19, F-14) ---------------------------------------------------


async def test_key_is_redacted_even_when_the_server_echoes_it_without_the_prefix(monkeypatch):
    client = LiveClient(ToolMap(operations={}), server=object())
    client._secret = "sk_live:AbCdEf1234567890"
    request = httpx.Request("GET", "https://x.invalid/mcp")
    for echoed in (
        "key sk_live:AbCdEf1234567890 bad",
        "key AbCdEf1234567890 bad",
        "a AbCdEf1234567890 sk_live:AbCdEf1234567890",
    ):
        client.http_failures.clear()
        await client._record_http_failure(httpx.Response(401, text=echoed, request=request))
        assert "AbCdEf1234567890" not in client.http_failures[0].body


def test_oversized_tool_results_are_refused(monkeypatch):
    from mcp.types import CallToolResult, TextContent

    from stray_control.live import mcp_client

    monkeypatch.setattr(mcp_client, "MAX_RESULT_CHARS", 100)
    big = CallToolResult(content=[TextContent(type="text", text="[" + "1," * 100 + "1]")])
    with pytest.raises(McpToolError, match="limit"):
        mcp_client.parse_tool_result(big, "get-x")
    ok = CallToolResult(content=[TextContent(type="text", text="[1,2]")])
    assert mcp_client.parse_tool_result(ok, "get-x") == [1, 2]


async def test_a_scan_stops_when_the_server_sends_too_much(tmp_path, live, make_settings, monkeypatch):
    from stray_control.live import mcp_client
    from stray_control.scan import scan_tenant

    settings, tenant = make_settings(write_repo(tmp_path / "repo", live))
    monkeypatch.setattr(mcp_client, "MAX_SCAN_CHARS", 500)
    result = await scan_tenant(settings, tenant, server=fake_iru_mcp(live))
    assert any("more than" in e and "one scan" in e for e in result.errors)


def test_huge_diffs_are_truncated_with_a_notice():
    from stray_control.drift.normalize import MAX_DIFF_CHARS, unified

    text = unified("a\n" * 10, "".join(f"line {i} of a very large change\n" for i in range(40_000)), "script")
    assert len(text) < MAX_DIFF_CHARS + 200 and text.rstrip().splitlines()[-1].startswith("\\ diff truncated")
    assert unified("a\n", "b\n", "script").count("truncated") == 0


def test_old_scans_are_pruned_per_tenant():
    from datetime import UTC, datetime

    from sqlmodel import select

    from stray_control.demo import demo_result
    from stray_control.store.db import Store
    from stray_control.store.models import FindingRecord, ScanStatus

    store = Store("sqlite://", retain_scans=3)
    for tenant in ("a", "b"):
        for _ in range(5):
            record = store.start_scan(tenant)
            store.complete_scan(record.id, demo_result(tenant, drifted=True, started=datetime.now(UTC)))
    running = store.start_scan("a")  # an unfinished scan is never pruned
    store.prune("a")
    scans_a, total_a = store.list_scans("a", limit=50)
    scans_b, total_b = store.list_scans("b", limit=50)
    assert total_a == 4 and total_b == 3  # a: newest 3 finished + the running one; b: newest 3
    assert any(s.id == running.id and s.status == ScanStatus.RUNNING for s in scans_a)
    assert [s.id for s in scans_b] == [10, 9, 8]  # the newest ones survive
    with store.session() as session:
        owners = {f.scan_id for f in session.exec(select(FindingRecord)).all()}
    assert owners <= {s.id for s in scans_a + scans_b}  # no orphaned findings

    keep_all = Store("sqlite://", retain_scans=0)
    for _ in range(4):
        record = keep_all.start_scan("a")
        keep_all.complete_scan(record.id, demo_result("a", drifted=False, started=datetime.now(UTC)))
    assert keep_all.list_scans("a")[1] == 4


# --- strict config -----------------------------------------------------------------------------------------


def _tenant_dict(**extra):
    return {
        "name": "t",
        "mcp": {"url": "https://t.connect.iru.com/mcp", "profile_id": "p", "api_key_ref": "env:K"},
        "iructl": {"tenant_url": "https://t.api.iru.com", "token_ref": "env:T"},
        "repo": {"path": "/tmp"},
        **extra,
    }


def test_a_dotted_key_is_an_error_that_explains_yaml_nesting(tmp_path):
    """``iructl.enabled: true`` is one key with a dot in YAML. It used to be ignored, leaving remediation off."""
    import yaml

    from stray_control.config import ConfigError, load_settings

    config = tmp_path / "strayctl.yaml"
    config.write_text(yaml.safe_dump({"tenants": [_tenant_dict(**{"iructl.enabled": True})]}))
    with pytest.raises(ConfigError) as caught:
        load_settings(config)
    message = str(caught.value)
    assert "tenants.0.iructl.enabled" in message and "one key containing a dot" in message
    assert "'iructl:' line" in message and "'enabled:' indented" in message


def test_unknown_keys_are_rejected_at_every_level_without_echoing_their_values(tmp_path):
    import yaml

    from stray_control.config import ConfigError, load_settings

    tenant = _tenant_dict(mcpp={"oops": 1})
    tenant["iructl"]["enable"] = "sk_live:SHOULD-NOT-BE-PRINTED"
    config = tmp_path / "strayctl.yaml"
    config.write_text(yaml.safe_dump({"tenants": [tenant], "port_number": 1}))
    with pytest.raises(ConfigError) as caught:
        load_settings(config)
    message = str(caught.value)
    assert "tenants.0.mcpp" in message and "tenants.0.iructl.enable" in message and "port_number" in message
    assert "SHOULD-NOT-BE-PRINTED" not in message and "input_value" not in message


def test_the_shipped_example_configs_still_load():
    from pathlib import Path

    import yaml

    from stray_control.config import Settings

    root = Path(__file__).resolve().parents[2] / "config"
    for name in ("strayctl.example.yaml", "strayctl.dev-template.yaml"):
        Settings.model_validate(yaml.safe_load((root / name).read_text()))
