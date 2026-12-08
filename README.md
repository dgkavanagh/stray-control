# Iru Drift Orchestrator

Compares live Iru tenant state (read through the **Iru MCP server**, with a read-only token) against an
**iructl** config-as-code repository. It then fixes deviations with targeted `iructl push` runs, which use a
separate write token.

Status: **Phase 0 (discovery, verified against the dev tenant) and Phase 1 (drift engine + CLI)** are implemented. The web UI, the
remediation runner and PR mode come next; see the plan.

## Layout
```
backend/src/iru_orchestrator/
  config.py            settings, tenants, secret refs (env:/file:/keyring:)
  live/mcp_client.py   MCP client: read-only guard, rate limiter, pagination
  live/tool_map.py     logical operation -> MCP tool name mapping
  live/reader.py       live snapshot (profiles, scripts, apps, Blueprint assignments)
  repo/reader.py       loads the iructl repo using iructl's own models
  drift/               normalisation, field-level diff, findings
  scan.py              one-tenant scan
  discover.py          Phase 0 tool discovery
  cli.py               `iru-orch discover | scan`
  mcp_tool_map.yaml    verified Iru MCP tool map (shipped in the package)
config/
  orchestrator.example.yaml  tenant config example
```

## Setup
```sh
cd backend
uv sync
uv run pytest            # 25 tests: a real iructl repo vs an in-process fake Iru MCP server
```

## Phase 0: discover your tenant's MCP tools
1. In Iru, go to **Access > API tokens > Add Token**, turn on **Enable MCP**, and grant **GET permissions
   only** for Library items (custom profiles, scripts, apps), Blueprints and Self Service categories.
   Record the MCP URL, the `X-MCP-Profile` ID and the `X-API-Key` value (`sk_live:...`) from the
   **MCP configuration**. They are shown only once. The key is **not** the regular API token; using the
   token gives HTTP 401.
2. Run discovery:
   ```sh
   export IRU_DEV_MCP_KEY='sk_live:...'
   uv run iru-orch discover \
     --url https://<tenant>.connect.iru.com/mcp-server/connector/kandji/tools \
     --profile-id <profile-id> --key-ref env:IRU_DEV_MCP_KEY --sample --out ../discovery
   ```
3. Review the files written to `discovery/`:
   - `readonly_report.txt`: which tools the server marks as able to write. Iru lists **every** tool whatever
     the token's permissions, so WRITE entries here are expected and don't mean the token can write.
   - `tools.json` and `samples/`: the real tool names and response shapes.
   - `mcp_tool_map.draft.yaml`: compare with `backend/src/iru_orchestrator/mcp_tool_map.yaml`.

## How read-only access is enforced
Iru's MCP server lists all 134 tools (59 of which can write) to every token, so the tool list can't
prove a token is read-only. Two independent controls apply:
1. **Token permissions (Iru side):** the MCP token is granted only list/get permissions.
2. **Allowlist (this tool):** the client calls only the tools named in the tool map (`mcp_tool_map.yaml`). A scan
   stops before making any call if a mapped tool is missing or isn't marked read-only (`readOnlyHint`).
   Tools outside the map are refused, and tools marked destructive are never called, not even by
   discovery.

`readonly_enforcement` per tenant: `mapped` (default), `all` (refuse if the server lists any write tool;
for servers that filter their tool list by permission), or `warn` (not recommended).

## Scan
```sh
cp config/orchestrator.example.yaml orchestrator.yaml   # edit tenants
cd backend
IRU_ORCH_CONFIG=../orchestrator.yaml uv run iru-orch scan dev           # human summary
IRU_ORCH_CONFIG=../orchestrator.yaml uv run iru-orch scan dev --json    # full findings
```
Exit codes: `0` = in sync, `1` = drift found, `2` = configuration error, `3` = some data could not be read.

### Finding statuses
| status | meaning | action |
|---|---|---|
| `in_sync` | iructl `diff_hash` matches, or the only differences are formatting | - |
| `drifted` | the live content or settings differ from the repo | `push --id <id> --force` |
| `missing_live` | in the repo, not in the tenant | `push --path <dir>` |
| `unmanaged` | in the tenant, not in the repo | import (pull to a branch or PR) only |
| `assignment_missing` | an `ensure_blueprints` entry is not assigned | `--preview push --id` |
| `assignment_extra` | an assignment that isn't declared | flag only (iructl cannot unassign) |
| `error` | could not be evaluated, e.g. an unknown Blueprint name | fix the repo |
