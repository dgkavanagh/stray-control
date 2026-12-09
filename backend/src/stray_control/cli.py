"""Command line entry point: ``strayctl discover``, ``scan`` and ``serve``."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path

from pydantic import ValidationError

from .config import ConfigError, McpConfig, ResourceType, SecretRefError, load_settings
from .drift.models import Status
from .live.mcp_client import LiveClient, McpConnectionError, McpToolError, ReadOnlyViolation
from .repo.reader import RepoError
from .textsafe import sanitize as safe


def _cmd_discover(args: argparse.Namespace) -> int:
    from .discover import discover

    if args.tenant:
        mcp = load_settings(args.config).tenant(args.tenant).mcp
    else:
        if not (args.url and args.profile_id):
            print("discover needs --tenant, or --url and --profile-id", file=sys.stderr)
            return 2
        mcp = McpConfig(
            url=args.url, profile_id=args.profile_id, api_key_ref=args.key_ref, allow_custom_host=args.allow_custom_host
        )

    sample = "raw" if args.sample_raw else "shape" if args.sample else "none"
    summary = asyncio.run(discover(lambda tm: LiveClient(tm, config=mcp), Path(args.out), sample=sample))
    print(json.dumps(summary, indent=2))
    if summary["write_tools"]:
        print(
            f"\nNote: the server lists {len(summary['write_tools'])} write-capable tool(s). Iru lists every tool "
            "whatever the token's permissions, so this alone does not mean the token can write. The "
            "strayctl only calls read-only tools named in the tool map.",
            file=sys.stderr,
        )
    return 0


def _cmd_scan(args: argparse.Namespace) -> int:
    from .scan import scan_tenant

    settings = load_settings(args.config)
    tenant = settings.tenant(args.tenant)
    resources = [ResourceType(r) for r in args.resource] if args.resource else None
    result = asyncio.run(scan_tenant(settings, tenant, resources=resources, plist_ignore=tuple(args.ignore_key)))

    if args.json:
        print(result.model_dump_json(indent=2))
    else:
        color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
        counts = result.counts()
        dirty = " (dirty)" if result.repo_dirty else ""
        print(f"Tenant {safe(result.tenant)}  repo {safe((result.repo_commit or 'no-git')[:10])}{dirty}")
        print("  " + "  ".join(f"{k}={v}" for k, v in sorted(counts.items())) + f"  mcp_calls={result.mcp_calls}")
        for finding in result.drift:
            print(
                f"  [{finding.status}] {finding.resource_type} {safe(finding.name)} ({safe(finding.item_id)}) "
                f"-> {finding.action}"
            )
            for diff in finding.diffs:
                detail = "; ".join(diff.changes[:5]) if diff.changes else f"{diff.repo!r} -> {diff.live!r}"
                print(f"      {safe(diff.kind)}:{safe(diff.path)}: {safe(detail)}")
                if args.diff and diff.text_diff:
                    for line in diff.text_diff.rstrip("\n").splitlines():
                        print(f"        {_colour(safe(line), color)}")
            if finding.note:
                print(f"      note: {safe(finding.note)}")
        for error in result.errors:
            print(f"  ERROR {safe(error)}", file=sys.stderr)
    if result.errors:
        return 3
    return 1 if any(f.status is not Status.IN_SYNC for f in result.findings) else 0


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .api.app import create_app
    from .api.auth import SessionTokenAuth
    from .config import Mode

    if args.demo:
        from .demo import create_demo_app

        host, port = args.host or "127.0.0.1", args.port or 8765
        if host not in {"127.0.0.1", "localhost", "::1"}:
            print(f"error: the demo only binds to loopback (got {host})", file=sys.stderr)
            return 2
        auth = SessionTokenAuth()
        print("Stray-Control DEMO (synthetic data, no tenant or network)  (Ctrl-C to stop)")
        print(f"Open: {_session_url(host, port, auth.token)}", flush=True)
        uvicorn.run(create_demo_app(auth), host=host, port=port, log_level="warning")
        return 0

    settings = load_settings(args.config)
    host = args.host or settings.host
    port = args.port or settings.port
    if settings.mode is Mode.LOCAL and host not in {"127.0.0.1", "localhost", "::1"}:
        print(
            f"error: local mode has no login, so it only binds to loopback (got {host}). "
            "Use mode: server (with OIDC) to serve other machines.",
            file=sys.stderr,
        )
        return 2
    if settings.mode is Mode.SERVER:
        print("error: server mode (OIDC) is not implemented yet; use mode: local", file=sys.stderr)
        return 2
    if not settings.tenants:
        print("warning: no tenants configured; the app will be empty", file=sys.stderr)
    auth = SessionTokenAuth()
    print("Stray-Control  (Ctrl-C to stop)")
    print(f"Open: {_session_url(host, port, auth.token)}", flush=True)
    uvicorn.run(create_app(settings, auth=auth), host=host, port=port, log_level="debug" if args.verbose else "warning")
    return 0


def _session_url(host: str, port: int, token: str) -> str:
    """The URL to open: the token is in the fragment, so it is never sent to the server or logged."""
    shown = f"[{host}]" if ":" in host else host
    return f"http://{shown}:{port}/#t={token}"


def _colour(line: str, enabled: bool) -> str:
    if not enabled:
        return line
    if line.startswith(("+++", "---")):
        return f"\033[1m{line}\033[0m"
    if line.startswith("+"):
        return f"\033[32m{line}\033[0m"
    if line.startswith("-"):
        return f"\033[31m{line}\033[0m"
    if line.startswith("@@"):
        return f"\033[36m{line}\033[0m"
    return line


def main(argv: list[str] | None = None) -> int:
    # --config / -v are accepted before or after the subcommand. Subcommand copies use SUPPRESS so
    # an omitted option there doesn't overwrite a value given before the subcommand.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--config", type=Path, default=argparse.SUPPRESS, help="strayctl.yaml (default: $STRAYCTL_CONFIG)"
    )
    common.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS)

    parser = argparse.ArgumentParser(
        prog="strayctl",
        description="Stray-Control: config-drift detection and remediation for Iru",
        parents=[common],
        epilog=(
            "examples:\n"
            "  strayctl --config strayctl.yaml scan dev\n"
            "  strayctl discover --url <mcp-url> --profile-id <id>"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", metavar="{discover,scan,serve}")

    d = sub.add_parser("discover", parents=[common], help="Phase 0: list MCP tools, check read-only, draft a tool map")
    d.add_argument("--tenant", help="Use the MCP settings of a configured tenant")
    d.add_argument("--url", help="MCP URL, e.g. https://<tenant>.connect.iru.com/mcp-server/connector/kandji/tools")
    d.add_argument("--profile-id", help="X-MCP-Profile value")
    d.add_argument(
        "--key-ref",
        default="prompt:Iru MCP key (X-API-Key from the MCP configuration, sk_live:... - not the API token)",
        help="Where to read the MCP key: prompt:<label> (default, hidden input), env:NAME, file:/path, "
        "keyring:service/user. Never pass the key itself on the command line.",
    )
    d.add_argument(
        "--allow-custom-host",
        action="store_true",
        help="Send the key to a --url that is not an Iru host (*.iru.com, *.kandji.io): only for a proxy you control",
    )
    d.add_argument("--out", default="discovery", help="Output directory (default: ./discovery)")
    d.add_argument(
        "--sample",
        action="store_true",
        help="Also call argument-free read-only tools and save the STRUCTURE of each response "
        "(field names, types, lengths). No values are written.",
    )
    d.add_argument(
        "--sample-raw",
        action="store_true",
        help="Save full responses including tenant data. Only for a disposable test tenant.",
    )
    d.set_defaults(func=_cmd_discover)

    s = sub.add_parser("scan", parents=[common], help="Compare a tenant's live state with its config repo")
    s.add_argument("tenant")
    s.add_argument("--resource", action="append", choices=[r.value for r in ResourceType])
    s.add_argument("--ignore-key", action="append", default=[], help="Plist key to ignore in profile comparisons")
    s.add_argument("--json", action="store_true", help="Emit the full ScanResult as JSON")
    s.add_argument(
        "--diff",
        action="store_true",
        help="Show changed lines (repo '-' vs live '+') for drifted content. Prints item content: "
        "take care when sharing the output.",
    )
    s.set_defaults(func=_cmd_scan)

    v = sub.add_parser("serve", parents=[common], help="Run the web app (API + UI) on this machine")
    v.add_argument("--host", help="Bind address (default from config, 127.0.0.1)")
    v.add_argument("--port", type=int, help="Port (default from config, 8765)")
    v.add_argument("--demo", action="store_true", help="Serve synthetic data: no config, tenant or network needed")
    v.set_defaults(func=_cmd_serve)

    args = parser.parse_args(argv)
    # Defaults filled in here, not via set_defaults: parents= shares the option objects with the
    # subcommands, so a parser-level default would overwrite a --config given before the subcommand.
    args.config = getattr(args, "config", None)
    args.verbose = getattr(args, "verbose", False)
    if args.command is None:
        parser.print_help(sys.stderr)
        print(
            "\nstrayctl: error: missing a command - e.g. 'strayctl --config strayctl.yaml scan dev'",
            file=sys.stderr,
        )
        return 2
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING, format="%(levelname)s %(name)s: %(message)s"
    )
    try:
        return args.func(args)
    except (
        ConfigError,
        RepoError,
        SecretRefError,
        ReadOnlyViolation,
        McpToolError,
        McpConnectionError,
        KeyError,
        ValidationError,
    ) as error:
        print(f"error: {safe(error)}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
