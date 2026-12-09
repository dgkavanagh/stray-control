"""Direct-mode remediation: push repo state to a tenant with ``iructl``.

This is the only module that resolves the iructl write token. The order is fixed:

1. gates and validation (nothing is read from a secret store yet),
2. confirm-by-hash: re-read the repo item and the live item and refuse if either differs from what the user saw,
3. write the audit record,
4. resolve the token and run iructl with a minimal environment,
5. finish the audit record.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ..config import ApprovalMode, ResourceType, Settings, TenantConfig, resolve_secret
from ..drift.models import Action
from ..drift.normalize import member_from_payload
from ..live.mcp_client import LiveClient
from ..live.reader import LiveReader
from ..repo.reader import MEMBER_TYPES, RepoError, RepoReader
from ..scan import repo_root, tool_map_for
from ..store.db import Store
from ..store.models import RemediationRecord
from ..textsafe import sanitize
from .record import changed_paths, describe_paths, record_sync
from .validate import InvalidRemediationInput, canonical_item_id, member_directory

log = logging.getLogger(__name__)

ALLOWED_ACTIONS = {Action.PUSH, Action.CREATE}
TIMEOUT_SECONDS = 300
MAX_OUTPUT_CHARS = 4000
# Passed through when set: proxies and CA bundles are needed on some networks and are not credentials of ours.
PASSTHROUGH_ENV = ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy",
                   "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE")  # fmt: skip
DEFAULT_COMMAND = (sys.executable, "-m", "iructl")  # the iructl installed next to this program, not one on PATH


PROMPT_TOKEN_MESSAGE = (
    "The write token uses a prompt: reference, which needs a terminal and cannot be asked for by the web app. "
    "Use env:, file:, keyring: or op:// in iructl.token_ref."
)


def token_needs_terminal(tenant: TenantConfig) -> bool:
    """True when the write token would have to be typed at a terminal. Looks at the scheme only, never the value."""
    return tenant.iructl.token_ref.startswith("prompt:")


class RemediationRefused(Exception):
    """The request was not run. ``conflict`` marks a state mismatch (HTTP 409) rather than a bad request (422)."""

    def __init__(self, message: str, *, conflict: bool = False) -> None:
        super().__init__(message)
        self.conflict = conflict


@dataclass(frozen=True)
class RemediationRequest:
    """What the user confirmed: the finding's identity, plus the hashes and commit they were shown."""

    resource_type: ResourceType
    action: Action
    item_id: str
    repo_hash: str | None
    live_hash: str | None
    repo_commit: str | None
    principal: str


@dataclass(frozen=True)
class RemediationOutcome:
    record_id: int
    ok: bool
    exit_code: int | None
    output: str
    ran: bool = True  # False when iructl was never started (for example the write token could not be read)


def build_argv(
    command: tuple[str, ...], tenant: TenantConfig, root: Path, request: RemediationRequest, folder: Path
) -> list[str]:
    """The exact command line. Values are attached with ``=`` so none can be read as an option, and the set of
    flags is fixed: there is no way to produce ``--all`` or ``--clean`` (which deletes remote items)."""
    argv = [
        *command, f"--repo={root}", "--no-git", "--log=-",
        request.resource_type.value, "push", f"--tenant-url={tenant.iructl.tenant_url}",
    ]  # fmt: skip
    if request.action is Action.PUSH:
        argv += ["--force", f"--id={request.item_id}"]
    else:
        argv += [f"--path={folder}"]
    return argv


def child_env(token: str, tenant_url: str, home: Path) -> dict[str, str]:
    """Nothing is inherited. HOME is an empty private folder so no user-level iructl or git config applies.

    The repository's own ``.iructl`` file can set ``tenant_url``, ``preview`` and ``git_enabled`` for iructl. The
    tenant URL is passed as a flag and preview/git are pinned by environment variables, because a flag or an
    environment variable outranks the repo file; otherwise whoever can edit the repo could redirect the token or
    turn on preview features (which push Blueprint assignments)."""
    env = {
        "PATH": os.pathsep.join([str(Path(sys.executable).parent), "/usr/bin", "/bin"]),
        "HOME": str(home), "LANG": "en_US.UTF-8", "PYTHONIOENCODING": "utf-8",
        "IRUCTL_TOKEN": token, "IRUCTL_TENANT": tenant_url, "IRUCTL_PREVIEW": "false", "IRUCTL_GIT_ENABLED": "false",
    }  # fmt: skip
    env.update({name: os.environ[name] for name in PASSTHROUGH_ENV if name in os.environ})
    return env


def clean_output(text: str, secret: str) -> str:
    if secret:
        text = text.replace(secret, "[token]")
    text = sanitize(text)
    return text if len(text) <= MAX_OUTPUT_CHARS else text[:MAX_OUTPUT_CHARS] + "\n[output truncated]"


class Remediator:
    """Runs confirmed remediations, one at a time per tenant."""

    def __init__(
        self, settings: Settings, store: Store, *, command: tuple[str, ...] = DEFAULT_COMMAND, server: Any = None
    ) -> None:
        self.settings = settings
        self.store = store
        self.command = command
        self._server = server  # an in-process MCP server for tests; None means the tenant's real endpoint
        self._running: set[str] = set()

    def is_running(self, tenant: str) -> bool:
        return tenant in self._running

    async def remediate(self, tenant: TenantConfig, request: RemediationRequest) -> RemediationOutcome:
        if tenant.name in self._running:
            raise RemediationRefused(f"A remediation of '{tenant.name}' is already running", conflict=True)
        self._running.add(tenant.name)  # no await between the check and this line
        try:
            return await self._remediate(tenant, request)
        finally:
            self._running.discard(tenant.name)

    async def _remediate(self, tenant: TenantConfig, request: RemediationRequest) -> RemediationOutcome:
        # 1. gates
        if not tenant.iructl.enabled:
            raise RemediationRefused(f"Remediation is not enabled for '{tenant.name}' (set iructl.enabled: true)")
        if tenant.approval is not ApprovalMode.DIRECT:
            raise RemediationRefused(f"'{tenant.name}' uses pull-request approval; direct remediation is refused")
        if token_needs_terminal(tenant):
            raise RemediationRefused(PROMPT_TOKEN_MESSAGE)
        if request.action not in ALLOWED_ACTIONS:
            raise RemediationRefused(f"The '{request.action}' action cannot be run automatically")
        try:
            item_id = canonical_item_id(request.item_id)
        except InvalidRemediationInput as error:
            raise RemediationRefused(str(error)) from error
        request = replace(request, item_id=item_id)

        # 2. confirm-by-hash, against fresh reads
        root, folder = await asyncio.to_thread(self._check_repo, tenant, request)
        await self._check_live(tenant, request)

        # 3. audit first
        argv = build_argv(self.command, tenant, root, request, folder)
        record = await asyncio.to_thread(
            self.store.start_remediation,
            RemediationRecord(
                tenant=tenant.name,
                principal=request.principal,
                resource_type=request.resource_type.value,
                item_id=item_id,
                action=request.action.value,
                argv=argv,
                repo_commit=request.repo_commit,
                repo_hash=request.repo_hash,
                live_hash=request.live_hash,
            ),  # fmt: skip
        )
        assert record.id is not None

        # 4. only now the token is read, and only to hand it to the child
        token = ""
        ran = False
        home = Path(tempfile.mkdtemp(prefix="strayctl-home-"))
        try:
            try:
                token = (await asyncio.to_thread(resolve_secret, tenant.iructl.token_ref)).get_secret_value()
            except Exception as error:  # noqa: BLE001 - recorded in the audit row below
                log.warning("remediation %s: the write token could not be read (%s)", record.id, type(error).__name__)
                code = None
                output = f"The write token could not be read, so nothing was sent to the tenant. {error}"
            else:
                ran = True  # from here on the tenant may have changed, whatever happens next
                try:
                    code, output = await self._run(argv, child_env(token, tenant.iructl.tenant_url, home), root)
                except Exception as error:  # noqa: BLE001 - whatever happened must end up in the audit record
                    log.exception("remediation %s failed while running iructl", record.id)
                    code, output = None, f"{type(error).__name__}: {error}"
            output = clean_output(output, token)
            ok = code == 0
            if ran:  # iructl rewrites the item's files after a push; keep the tree clean for the next one
                if ok:
                    note = await asyncio.to_thread(record_sync, root, folder, request.resource_type.value, item_id)
                else:
                    paths = await asyncio.to_thread(changed_paths, root)
                    note = (
                        f"[repository: changed files were left uncommitted: {describe_paths(paths)}]" if paths else ""
                    )
                if note:
                    output = f"{output}\n{note}" if output else note
            await asyncio.to_thread(self.store.finish_remediation, record.id, ok=ok, exit_code=code, output=output)
            return RemediationOutcome(record.id, ok, code, output, ran)
        finally:
            shutil.rmtree(home, ignore_errors=True)

    def _check_repo(self, tenant: TenantConfig, request: RemediationRequest) -> tuple[Path, Path]:
        try:
            root = repo_root(self.settings, tenant, refresh=False)  # never pull: the user confirmed this commit
            snap = RepoReader(root).snapshot([request.resource_type])
        except (RepoError, OSError) as error:
            raise RemediationRefused(f"The repository cannot be read: {error}") from error
        if snap.errors:
            raise RemediationRefused(f"The repository has errors: {snap.errors[0]}")
        if snap.dirty:
            raise RemediationRefused("The repository has uncommitted changes; commit or discard them", conflict=True)
        if snap.commit is None or snap.commit != request.repo_commit:
            raise RemediationRefused("The repository moved since the scan; scan again", conflict=True)
        member = snap.members.get(request.resource_type, {}).get(request.item_id)
        if member is None:
            raise RemediationRefused("The item is not in the repository", conflict=True)
        if member.diff_hash != request.repo_hash:
            raise RemediationRefused("The repository version changed since the scan; scan again", conflict=True)
        try:
            folder = member_directory(snap.root, member, MEMBER_TYPES[request.resource_type].directory_name)
        except InvalidRemediationInput as error:
            raise RemediationRefused(str(error)) from error
        return snap.root, folder

    async def _check_live(self, tenant: TenantConfig, request: RemediationRequest) -> None:
        client = LiveClient(
            tool_map_for(self.settings, tenant), config=None if self._server is not None else tenant.mcp,
            server=self._server, rate_per_hour=tenant.rate_budget_per_hour,
        )  # fmt: skip
        async with client:
            client.enforce_read_only(tenant.mcp.readonly_enforcement)
            live = await LiveReader(client).snapshot([request.resource_type], with_assignments=False)
        if live.errors or request.resource_type not in live.payloads:
            raise RemediationRefused(f"The tenant could not be read: {(live.errors or ['no data'])[0]}")
        payload = live.payloads[request.resource_type].get(request.item_id)
        if request.action is Action.CREATE:
            if payload is not None:
                raise RemediationRefused("The item now exists in the tenant; scan again", conflict=True)
            return
        if payload is None:
            raise RemediationRefused("The item no longer exists in the tenant; scan again", conflict=True)
        model = MEMBER_TYPES[request.resource_type]
        if member_from_payload(model, payload).diff_hash != request.live_hash:
            raise RemediationRefused("The tenant version changed since the scan; scan again", conflict=True)

    async def _run(self, argv: list[str], env: dict[str, str], cwd: Path) -> tuple[int | None, str]:
        proc = await asyncio.create_subprocess_exec(
            *argv, env=env, cwd=cwd, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )  # fmt: skip
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), TIMEOUT_SECONDS)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            return None, f"iructl did not finish within {TIMEOUT_SECONDS} s and was stopped; the tenant may be changed"
        return proc.returncode, out.decode("utf-8", errors="replace")
