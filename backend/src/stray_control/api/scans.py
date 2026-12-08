"""Runs scans in the background and records them, one at a time per tenant."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from ..config import ConfigError, Settings, TenantConfig
from ..drift.models import ScanResult
from ..store.db import Store
from ..store.models import ScanRecord

log = logging.getLogger(__name__)

ScanFn = Callable[[Settings, TenantConfig], Awaitable[ScanResult]]


class ScanRefused(Exception):
    """A scan cannot be started (reported to the client as HTTP 409/422)."""

    def __init__(self, message: str, *, conflict: bool = False) -> None:
        super().__init__(message)
        self.conflict = conflict


async def default_scan(settings: Settings, tenant: TenantConfig) -> ScanResult:
    from ..scan import scan_tenant

    return await scan_tenant(settings, tenant)


class ScanManager:
    def __init__(self, settings: Settings, store: Store, scan_fn: ScanFn = default_scan) -> None:
        self.settings = settings
        self.store = store
        self._scan_fn = scan_fn
        self._running: dict[str, asyncio.Task[Any]] = {}

    def is_scanning(self, tenant: str) -> bool:
        return tenant in self._running

    def start(self, tenant: TenantConfig) -> ScanRecord:
        if self.is_scanning(tenant.name):
            raise ScanRefused(f"A scan of '{tenant.name}' is already running", conflict=True)
        # Secrets typed at a terminal prompt would block the server's event loop, so the web API refuses them.
        if tenant.mcp.api_key_ref.startswith("prompt:"):
            raise ScanRefused(
                "This tenant's MCP key uses a prompt: reference, which needs a terminal. "
                "Use env:, file: or keyring: to scan from the web app, or run 'strayctl scan'."
            )
        record = self.store.start_scan(tenant.name)
        assert record.id is not None
        task = asyncio.create_task(self._run(record.id, tenant), name=f"scan-{tenant.name}-{record.id}")
        self._running[tenant.name] = task
        task.add_done_callback(lambda _t, name=tenant.name: self._running.pop(name, None))
        return record

    async def _run(self, scan_id: int, tenant: TenantConfig) -> None:
        try:
            result = await self._scan_fn(self.settings, tenant)
            await asyncio.to_thread(self.store.complete_scan, scan_id, result)
        except asyncio.CancelledError:
            await asyncio.to_thread(self.store.fail_scan, scan_id, "Cancelled: the server was shutting down")
            raise
        except Exception as error:  # noqa: BLE001 - any failure must end up on the scan record
            log.exception("scan %s of tenant %s failed", scan_id, tenant.name)
            message = str(error) if isinstance(error, ConfigError | ValueError | RuntimeError) else repr(error)
            await asyncio.to_thread(self.store.fail_scan, scan_id, message[:1000])

    async def shutdown(self) -> None:
        for task in list(self._running.values()):
            task.cancel()
        await asyncio.gather(*self._running.values(), return_exceptions=True)
