"""Read-only MCP client for the Iru MCP server.

Credential separation: this module receives only the MCP key (X-API-Key) and profile ID.
It never sees the iructl write token.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
from mcp.types import CallToolResult, TextContent, Tool

from ..config import McpConfig, check_mcp_destination, resolve_secret
from ..textsafe import sanitize
from .tool_map import Envelope, Operation, ToolMap, dig

log = logging.getLogger(__name__)


class McpToolError(RuntimeError):
    """The MCP server returned an error result for a tool call."""


class ReadOnlyViolation(RuntimeError):
    """The MCP token exposes tools that can change tenant state."""


class McpConnectionError(RuntimeError):
    """Could not open an MCP session (HTTP/auth/network failure)."""


@dataclass(frozen=True)
class HttpFailure:
    status: int
    method: str
    path: str
    body: str


def _first_leaf(error: BaseException) -> BaseException:
    while isinstance(error, BaseExceptionGroup) and error.exceptions:
        error = error.exceptions[0]
    return error


def explain_http_failure(failure: HttpFailure, url: str) -> str:
    """Turn the HTTP status the MCP SDK hides behind a generic error into actionable advice."""
    head = f"Iru MCP server answered HTTP {failure.status} to {failure.method} {failure.path}"
    body = f"\n  Server said: {failure.body}" if failure.body else ""
    if failure.status in (401, 403):
        hints = [
            "you used the MCP key (X-API-Key in the token's MCP configuration), not the API token itself",
            "the key was pasted in full, including the 'sk_live:' prefix",
            "the profile ID comes from the same token's MCP configuration (X-MCP-Profile)",
            "the token has 'Enable MCP' turned on and has not been revoked or edited to have no permissions",
            f"the URL host matches your tenant and region ({url.split('/')[2]})",
        ]
        return f"{head}: credentials were rejected.{body}\n  Check that:\n" + "\n".join(f"  - {h}" for h in hints)
    if failure.status == 429:
        return f"{head}: rate limit exceeded (10,000 requests/hour shared by the tenant). Try again later.{body}"
    if failure.status >= 500:
        return f"{head}: server error. Try again later; if it persists, contact Iru support.{body}"
    return f"{head}.{body}"


# Verbs that indicate a tool changes state. Matched against word parts of the tool name.
_WRITE_VERBS = {
    "create", "update", "delete", "remove", "assign", "unassign", "add", "set", "patch", "put", "post",
    "erase", "lock", "wipe", "restart", "shutdown", "reinstall", "renew", "send", "clear", "enable", "disable",
    "upload", "move", "rename", "blank", "unlock", "activate", "deactivate", "reset", "push", "execute", "run",
}  # fmt: skip
_SPLIT = re.compile(r"[^a-zA-Z0-9]+|(?<=[a-z0-9])(?=[A-Z])")


@dataclass(frozen=True)
class ToolAssessment:
    name: str
    writes: bool
    reason: str


def assess_tool(tool: Tool) -> ToolAssessment:
    """Decide whether a tool may write. Annotations win; otherwise fall back to the name."""
    ann = tool.annotations
    if ann is not None:
        if ann.read_only_hint is True:
            return ToolAssessment(tool.name, False, "annotated readOnlyHint=true")
        if ann.destructive_hint is True:
            return ToolAssessment(tool.name, True, "annotated destructiveHint=true")
        if ann.read_only_hint is False:
            return ToolAssessment(tool.name, True, "annotated readOnlyHint=false")
    words = {w.lower() for w in _SPLIT.split(tool.name) if w}
    hits = sorted(words & _WRITE_VERBS)
    if hits:
        return ToolAssessment(tool.name, True, f"name contains write verb(s): {', '.join(hits)}")
    method = re.match(r"^(post|put|patch|delete)[_\-]", tool.name, re.IGNORECASE)
    if method:
        return ToolAssessment(tool.name, True, f"name starts with HTTP method {method.group(1).upper()}")
    return ToolAssessment(tool.name, False, "no write indicators")


class RateLimiter:
    """Token bucket sized to an hourly request budget (the Iru limit is shared tenant-wide)."""

    def __init__(self, per_hour: int, burst: int | None = None) -> None:
        self.rate = per_hour / 3600.0
        self.capacity = float(burst or max(1, min(per_hour, 20)))
        self.tokens = self.capacity
        self.updated = time.monotonic()
        self._lock = asyncio.Lock()
        self.calls = 0

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    self.calls += 1
                    return
                await asyncio.sleep((1 - self.tokens) / self.rate)


_LIMITERS: dict[str, RateLimiter] = {}


def shared_limiter(url: str, per_hour: int) -> RateLimiter:
    """One limiter per MCP endpoint for the whole process.

    Iru's request limit is shared by the tenant, so every scan of an endpoint (web, CLI, any tenant entry that
    points at it) draws from the same bucket instead of getting a fresh burst each time. The smallest
    configured budget wins.
    """
    limiter = _LIMITERS.get(url)
    if limiter is None:
        limiter = _LIMITERS[url] = RateLimiter(per_hour)
    elif per_hour < limiter.rate * 3600:
        limiter.rate = per_hour / 3600.0
    return limiter


MAX_RESULT_CHARS = 25_000_000  # one tool result; Iru's largest realistic page is a small fraction of this
MAX_SCAN_CHARS = 150_000_000  # everything one client reads in one scan


def parse_tool_result(result: CallToolResult, tool: str) -> Any:
    """Extract JSON from a tool result: structured content first, else JSON in text blocks."""
    size = sum(len(b.text) for b in result.content if isinstance(b, TextContent))
    if size > MAX_RESULT_CHARS:
        raise McpToolError(f"MCP tool '{tool}' returned {size:,} characters (limit {MAX_RESULT_CHARS:,}); refusing it")
    text = "\n".join(block.text for block in result.content if isinstance(block, TextContent))
    if result.is_error:
        raise McpToolError(f"MCP tool '{tool}' failed: {sanitize(text[:500])}")
    if result.structured_content is not None:
        sc = result.structured_content
        # FastMCP-style servers wrap non-object returns as {"result": ...}
        if isinstance(sc, dict) and set(sc) == {"result"}:
            return sc["result"]
        return sc
    if not text.strip():
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # Some servers emit one JSON document per content block.
        blocks = [b.text for b in result.content if isinstance(b, TextContent)]
        try:
            return [json.loads(b) for b in blocks]
        except json.JSONDecodeError as error:
            raise McpToolError(f"MCP tool '{tool}' returned non-JSON text: {text[:200]!r}") from error


class LiveClient:
    """Async context manager wrapping an MCP session with rate limiting and tool-map lookups.

    ``server`` may be passed directly (an in-process MCPServer or any Transport) for tests;
    otherwise a Streamable HTTP connection is built from ``config``.
    """

    def __init__(
        self,
        tool_map: ToolMap,
        *,
        config: McpConfig | None = None,
        server: Any = None,
        rate_per_hour: int = 1000,
        http_transport: Any = None,
    ) -> None:
        if config is None and server is None:
            raise ValueError("LiveClient needs an McpConfig or a server")
        self.tool_map = tool_map
        self.config = config
        self._server = server
        # Real connections share one budget per endpoint; in-process test servers get their own.
        self.limiter = shared_limiter(config.url, rate_per_hour) if config is not None else RateLimiter(rate_per_hour)
        self.received = 0  # characters of tool results read so far by this client
        self.calls = 0  # this client's own count (the shared limiter's count spans scans)
        self._stack: AsyncExitStack | None = None
        self._client: Client | None = None
        self.tools: list[Tool] = []
        self.http_failures: list[HttpFailure] = []
        # Discovery only: allow calling read-only tools that are not in the tool map.
        self.allow_unmapped = False
        self._http_transport = http_transport  # tests only
        self._secret: str | None = None

    def _secret_forms(self) -> list[str]:
        """The key as given and without its 'sk_live:' prefix (servers may echo either), longest first."""
        if not self._secret:
            return []
        forms = {self._secret, self._secret.partition(":")[2]}
        return sorted((f for f in forms if len(f) >= 8), key=len, reverse=True)

    async def _record_http_failure(self, response: Any) -> None:
        if response.status_code < 400:
            return
        try:
            await response.aread()
            body = sanitize(response.text.strip().replace("\n", " ")[:300])
        except Exception:  # body is diagnostic only
            body = ""
        for secret in self._secret_forms():
            body = body.replace(secret, "<redacted>")
        self.http_failures.append(
            HttpFailure(response.status_code, response.request.method, response.request.url.path, body)
        )

    async def __aenter__(self) -> LiveClient:
        self._stack = AsyncExitStack()
        try:
            server = self._server
            if server is None:
                assert self.config is not None
                check_mcp_destination(self.config)
                key = resolve_secret(self.config.api_key_ref).get_secret_value().strip()
                self._secret = key
                if not key.startswith("sk_live:"):
                    log.warning(
                        "The MCP key does not start with 'sk_live:'; Iru expects the prefix as part of the value"
                    )
                headers = {"X-API-Key": key, "X-MCP-Profile": self.config.profile_id.strip()}
                if self._http_transport is None:
                    http = create_mcp_http_client(headers=headers)
                else:  # tests: same headers, mocked network
                    http = httpx2.AsyncClient(headers=headers, transport=self._http_transport)
                http.event_hooks["response"].append(self._record_http_failure)
                http = await self._stack.enter_async_context(http)
                server = streamable_http_client(self.config.url, http_client=http)
            self._client = await self._stack.enter_async_context(Client(server))
            self.tools = list((await self._client.list_tools()).tools)
        except BaseException as error:
            await self._stack.aclose()
            if isinstance(error, (KeyboardInterrupt, asyncio.CancelledError)):
                raise
            url = self.config.url if self.config else "<in-process>"
            if self.http_failures:
                raise McpConnectionError(explain_http_failure(self.http_failures[-1], url)) from None
            if isinstance(error, BaseExceptionGroup):
                leaf = _first_leaf(error)
                raise McpConnectionError(f"Could not open an MCP session with {url}: {leaf!r}") from leaf
            raise
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._stack is not None:
            await self._stack.aclose()

    # --- read-only guard -------------------------------------------------------------------

    def assess_tools(self) -> list[ToolAssessment]:
        return [assess_tool(t) for t in self.tools]

    def mapped_tools(self) -> set[str]:
        return {spec.tool for spec in self.tool_map.operations.values()}

    def enforce_read_only(self, mode: str = "mapped") -> list[ToolAssessment]:
        """Check read-only use of the server. Returns the write-capable tools it lists.

        * ``mapped``: every tool in the tool map must exist and be read-only (raise otherwise).
          Other tools may be listed - Iru lists all tools whatever the token's permissions - but
          ``call_raw`` refuses anything outside the map, so they are never called.
        * ``all``: raise if the server lists any write-capable tool.
        * ``warn``: log problems with mapped tools and continue.
        """
        assessments = {a.name: a for a in self.assess_tools()}
        writers = [a for a in assessments.values() if a.writes]
        if mode == "all" and writers:
            names = ", ".join(f"{a.name} ({a.reason})" for a in writers)
            raise ReadOnlyViolation(
                f"The MCP server lists {len(writers)} tool(s) that may change tenant state: {names}. "
                "Remove write permissions from the MCP token, or use readonly_enforcement: mapped "
                "if the server lists every tool regardless of permissions."
            )
        problems = []
        for name in sorted(self.mapped_tools()):
            if name not in assessments:
                problems.append(f"'{name}' is not offered by the server (check the tool map)")
            elif assessments[name].writes:
                problems.append(f"'{name}' may change tenant state ({assessments[name].reason})")
        if problems:
            message = "Tool map problem: " + "; ".join(problems)
            if mode == "warn":
                log.warning(message)
            else:
                raise ReadOnlyViolation(message)
        if writers:
            log.info("Server lists %d write-capable tools; none are in the tool map, so none will be called",
                     len(writers))  # fmt: skip
        return writers

    # --- calls ------------------------------------------------------------------------------

    async def call_raw(self, tool: str, arguments: dict[str, Any] | None = None) -> Any:
        """Call an allowed tool and return its data (unwrapped from the envelope, if configured)."""
        data, _ = await self._call(tool, arguments)
        return data

    async def _call(self, tool: str, arguments: dict[str, Any] | None = None) -> tuple[Any, str | None]:
        """Call a tool; return (data, next_token). Failures inside the envelope raise McpToolError."""
        if self._client is None:
            raise RuntimeError("LiveClient is not open")
        if tool not in {t.name for t in self.tools}:
            raise McpToolError(f"MCP server does not expose tool '{tool}'")
        if tool not in self.mapped_tools() and not self.allow_unmapped:
            # Allowlist: only tools named in the tool map are ever called.
            raise ReadOnlyViolation(f"Refusing to call '{tool}': it is not in the tool map")
        if assess_tool(next(t for t in self.tools if t.name == tool)).writes:
            # Never call a tool that looks like it writes, even if mapped by mistake or in discovery.
            raise ReadOnlyViolation(f"Refusing to call '{tool}': it looks like a write tool")
        for attempt in range(4):
            await self.limiter.acquire()
            self.calls += 1
            result = await self._client.call_tool(tool, arguments or {})
            raw = parse_tool_result(result, tool)
            self.received += sum(len(b.text) for b in result.content if isinstance(b, TextContent))
            if self.received > MAX_SCAN_CHARS:
                raise McpToolError(f"MCP server sent more than {MAX_SCAN_CHARS:,} characters in one scan; stopping")
            try:
                return unwrap(raw, self.tool_map.envelope, tool)
            except RetryLater as wait:
                if attempt == 3:
                    raise McpToolError(f"MCP tool '{tool}' is still rate limited after 3 retries") from None
                log.warning("%s rate limited; retrying in %.0fs", tool, wait.seconds)
                await asyncio.sleep(wait.seconds)
        raise AssertionError("unreachable")

    async def get(self, operation: Operation, **params: Any) -> Any:
        """Call a single-object operation and return the object at the spec's results path."""
        spec = self.tool_map.spec(operation)
        data = await self.call_raw(spec.tool, spec.render_args(**params))
        found = dig(data, spec.results)
        if found is None:
            raise McpToolError(f"{operation}: response has no '{spec.results or '<root>'}'")
        return found

    async def list(self, operation: Operation, **params: Any) -> list[Any]:
        """Call a list operation, following its pagination style, and return ALL rows.

        Anything that would make the result incomplete raises McpToolError: an incomplete
        list would otherwise be reported as items "missing" from the tenant.
        """
        spec = self.tool_map.spec(operation)
        pg = spec.pagination
        base_args = spec.render_args(**params)
        rows: list[Any] = []
        cursor: Any = None
        last_page: list[Any] | None = None
        for page in range(pg.max_pages):
            args = dict(base_args)
            match pg.style:
                case "offset":
                    args[pg.param] = page * pg.size
                    if pg.size_param:
                        args[pg.size_param] = pg.size
                case "page":
                    args[pg.param] = page + 1
                    if pg.size_param:
                        args[pg.size_param] = pg.size
                case "cursor" | "token" if cursor is not None:
                    args[pg.param] = cursor
            data, next_token = await self._call(spec.tool, args)
            items = dig(data, spec.results)
            if not isinstance(items, list):
                shape = type(items).__name__ if items is not None else "nothing"
                raise McpToolError(f"{operation}: expected a list at '{spec.results or '<root>'}', found {shape}")
            if pg.style in ("offset", "page") and items and items == last_page:
                raise McpToolError(f"{operation}: server returned the same page twice; it may ignore '{pg.param}'")
            last_page = items
            rows.extend(items)
            next_marker = dig(data, pg.next_field) if isinstance(data, dict) else None
            match pg.style:
                case "none":
                    if next_marker:
                        raise McpToolError(
                            f"{operation}: '{spec.tool}' returned only part of the results (next page "
                            f"exists but the tool takes no paging argument); refusing to use partial data"
                        )
                    return rows
                case "offset" | "page":
                    # Trust the server's "next" marker when present. Without one, stop only on an empty
                    # page: a short page is not proof of the end if the server caps the page size.
                    has_marker = isinstance(data, dict) and _has_path(data, pg.next_field)
                    if (has_marker and not next_marker) or (not has_marker and not items):
                        return rows
                case "cursor":
                    cursor = next_marker
                    if not cursor:
                        return rows
                case "token":
                    cursor = next_token
                    if not cursor:
                        return rows
        raise McpToolError(f"{operation}: more than max_pages={pg.max_pages} pages; refusing to use partial data")


class RetryLater(Exception):
    def __init__(self, seconds: float) -> None:
        super().__init__(seconds)
        self.seconds = seconds


def _has_path(data: Any, dotted: str) -> bool:
    parent, _, last = dotted.rpartition(".")
    container = dig(data, parent) if parent else data
    return isinstance(container, dict) and last in container


def unwrap(raw: Any, envelope: Envelope | None, tool: str) -> tuple[Any, str | None]:
    """Strip a response envelope; raise on failures it reports. Returns (data, next_token)."""
    if envelope is None:
        return raw, None
    if not isinstance(raw, dict) or dig(raw, envelope.detect) is None:
        raise McpToolError(f"MCP tool '{tool}' returned an unexpected shape (no '{envelope.detect}' envelope)")

    def field(path: str | None) -> Any:
        return dig(raw, path) if path else None

    data = dig(raw, envelope.data)
    status = field(envelope.status_code)
    code, message = field(envelope.error_code), field(envelope.error_message)
    failed = bool(code) or bool(message) or (isinstance(status, int) and status >= 400)
    if failed:
        retry_after = field(envelope.retry_after)
        if status == 429 and isinstance(retry_after, (int, float)) and retry_after > 0:
            raise RetryLater(min(float(retry_after), 120.0))
        detail = dig(data, envelope.error_detail) if envelope.error_detail and isinstance(data, dict) else None
        parts = [f"HTTP {status}" if status else None, code, detail or message, f"outcome={field(envelope.outcome)}"]
        hint = " - grant the token this permission" if status == 403 else ""
        raise McpToolError(f"MCP tool '{tool}' failed: " + sanitize(", ".join(str(p) for p in parts if p)) + hint)
    if data is None:
        raise McpToolError(f"MCP tool '{tool}' returned no data at '{envelope.data}'")
    token = field(envelope.next_token)
    return data, (str(token) if token else None)
