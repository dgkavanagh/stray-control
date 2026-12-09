"""What the API offers for remediation, and why it is sometimes refused."""

from __future__ import annotations

from ..config import ApprovalMode, TenantConfig
from ..drift.models import Action
from ..remediation.runner import ALLOWED_ACTIONS, PROMPT_TOKEN_MESSAGE, token_needs_terminal
from ..remediation.validate import InvalidRemediationInput, canonical_item_id
from ..store.models import FindingRecord, ScanRecord, ScanStatus
from .auth import Principal
from .schemas import RemediationPlan

REQUIRED_ROLE = "admin"
DEV_ENVIRONMENT = "dev"


def needs_typed_name(tenant: TenantConfig) -> bool:
    """Outside a dev tenant the user must type the tenant's name before anything is written."""
    return tenant.environment != DEV_ENVIRONMENT


def command_text(finding: FindingRecord) -> str:
    """The command as shown to the user. The real one adds fixed safety flags and absolute paths."""
    if finding.action == Action.PUSH.value:
        return f"iructl {finding.resource_type} push --force --id={finding.item_id}"
    return f"iructl {finding.resource_type} push --path={finding.repo_path or '<item folder>'}"


def refusal_reason(
    tenant: TenantConfig,
    finding: FindingRecord,
    scan: ScanRecord,
    latest_completed: ScanRecord | None,
    principal: Principal,
    *,
    busy: str | None,
) -> str | None:
    """Why this finding cannot be remediated now (None when it can). Cheap checks only: the runner re-checks
    against the repo and the tenant just before it writes."""
    if REQUIRED_ROLE not in principal.roles:
        return "Your account may not change tenants."
    if not tenant.iructl.enabled:
        return "Remediation is not enabled for this tenant (iructl.enabled in the config)."
    if tenant.approval is not ApprovalMode.DIRECT:
        return "This tenant uses pull-request approval; direct changes are off."
    if token_needs_terminal(tenant):
        return PROMPT_TOKEN_MESSAGE
    if scan.status != ScanStatus.COMPLETED or latest_completed is None or latest_completed.id != scan.id:
        return "This is not the tenant's latest completed scan. Open the latest scan, or scan again."
    if scan.repo_dirty:
        return "The repository had uncommitted changes at scan time. Commit or discard them, then scan again."
    if not scan.repo_commit:
        return "The repository is not under git, so the exact version cannot be confirmed."
    if finding.repo_hash is None:
        return "The finding has no repository version to push."
    if finding.action == Action.PUSH.value and finding.live_hash is None:
        return "The finding has no tenant version to confirm."
    try:
        canonical_item_id(finding.item_id)
    except InvalidRemediationInput:
        return "The item ID is not a valid UUID."
    return busy


def plan_for(
    tenant: TenantConfig,
    finding: FindingRecord,
    scan: ScanRecord,
    latest_completed: ScanRecord | None,
    principal: Principal,
    *,
    busy: str | None,
) -> RemediationPlan:
    if finding.action not in {a.value for a in ALLOWED_ACTIONS}:
        return RemediationPlan(offered=False, eligible=False)
    reason = refusal_reason(tenant, finding, scan, latest_completed, principal, busy=busy)
    return RemediationPlan(
        offered=True, eligible=reason is None, reason=reason, command=command_text(finding),
        environment=tenant.environment, confirm_tenant=needs_typed_name(tenant),
    )  # fmt: skip
