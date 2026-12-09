"""Run a drift scan for one tenant."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import ResourceType, Settings, TenantConfig
from .drift.engine import compare
from .drift.models import ScanResult
from .live.mcp_client import LiveClient
from .live.reader import LiveReader
from .live.tool_map import ToolMap
from .repo.reader import RepoError, RepoReader, git_env


def repo_root(settings: Settings, tenant: TenantConfig, *, refresh: bool = True) -> Path:
    """Local path of the tenant's iructl repo; clones/fast-forwards a managed checkout for git_url."""
    cfg = tenant.repo
    if cfg.path is not None:
        return (cfg.path / cfg.subdir).expanduser().resolve()

    checkout = (settings.data_dir / "repos" / tenant.name).resolve()
    if not (checkout / ".git").exists():
        settings.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        checkout.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _run_git(["clone", "--branch", cfg.branch, "--single-branch", "--", cfg.git_url or "", str(checkout)])
    elif refresh:
        _run_git(["-C", str(checkout), "fetch", "origin", cfg.branch])
        # Managed checkout: only ever fast-forward; never discard someone's local work silently.
        _run_git(["-C", str(checkout), "checkout", cfg.branch])
        _run_git(["-C", str(checkout), "merge", "--ff-only", f"origin/{cfg.branch}"])
    return (checkout / cfg.subdir).resolve()


def _run_git(args: list[str]) -> None:
    result = subprocess.run(["git", *args], capture_output=True, text=True, timeout=300, env=git_env())
    if result.returncode != 0:
        raise RepoError(f"git {' '.join(args[:3])} failed: {result.stderr.strip()[:500]}")


def tool_map_for(settings: Settings, tenant: TenantConfig) -> ToolMap:
    return ToolMap.load(tenant.tool_map or settings.tool_map)


async def scan_tenant(
    settings: Settings,
    tenant: TenantConfig,
    *,
    resources: list[ResourceType] | None = None,
    server: Any = None,
    plist_ignore: tuple[str, ...] = (),
) -> ScanResult:
    """Scan one tenant. ``server`` injects an MCP server/transport (tests); otherwise HTTP is used."""
    started = datetime.now(UTC)
    resources = resources or tenant.resources
    repo = RepoReader(repo_root(settings, tenant)).snapshot(resources)
    tool_map = tool_map_for(settings, tenant)

    client = LiveClient(
        tool_map, config=None if server is not None else tenant.mcp, server=server,
        rate_per_hour=tenant.rate_budget_per_hour,
    )  # fmt: skip
    async with client:
        client.enforce_read_only(tenant.mcp.readonly_enforcement)
        live = await LiveReader(client).snapshot(resources, with_assignments=tenant.preview)

    return compare(
        tenant.name, repo, live, resources=resources, check_assignments=tenant.preview,
        plist_ignore=plist_ignore, started_at=started,
    )  # fmt: skip
