"""Stray-Control configuration: run mode, tenants and secret references.

Configuration is read from a YAML file (``strayctl.yaml``) whose path comes from
``STRAYCTL_CONFIG``; ``STRAYCTL_*`` environment variables override top-level keys.

Secrets are never written in the config file itself. Each credential is a *reference*:

* ``env:NAME``            read from environment variable NAME
* ``file:/path/to/file``  read from a file (Docker/Kubernetes secrets)
* ``keyring:service/user`` read from the OS keychain (local mode)
* ``op://vault/item/field`` read from 1Password with the ``op`` CLI (``op read``); the reference is
                          only a pointer, the secret itself is never in the config or the arguments
* ``prompt:Label``        ask on the terminal with echo off (interactive CLI use); the value never
                          appears in shell history, process arguments or the environment
"""

from __future__ import annotations

import logging
import os
import re
from enum import StrEnum
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)

log = logging.getLogger(__name__)

# The MCP key is sent to whatever host the config names, so only Iru's domains are accepted by default.
IRU_HOST_SUFFIXES = ("iru.com", "kandji.io")


def is_iru_host(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return any(host == suffix or host.endswith("." + suffix) for suffix in IRU_HOST_SUFFIXES)


class Mode(StrEnum):
    LOCAL = "local"
    SERVER = "server"


class ApprovalMode(StrEnum):
    DIRECT = "direct"
    PULL_REQUEST = "pull_request"


class ResourceType(StrEnum):
    PROFILE = "profile"
    SCRIPT = "script"
    APP = "app"


class ConfigError(ValueError):
    """The strayctl configuration is missing or invalid."""


class SecretRefError(ValueError):
    """A secret reference could not be resolved."""


def _resolve_onepassword(ref: str) -> SecretStr:
    import shutil
    import subprocess

    if ref.count("/") < 4 or ref.endswith("/"):
        raise SecretRefError(f"'{ref}' must look like op://<vault>/<item>/<field>")
    op = shutil.which("op")
    if op is None:
        raise SecretRefError(
            "op:// references need the 1Password CLI ('op') on PATH: https://developer.1password.com/docs/cli"
        )
    try:
        result = subprocess.run([op, "read", "--no-newline", ref], capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired as error:
        raise SecretRefError(f"1Password CLI timed out reading {ref} (is it unlocked / approved?)") from error
    if result.returncode != 0:
        detail = result.stderr.strip().splitlines()[-1:] or ["unknown error"]
        raise SecretRefError(f"1Password CLI could not read {ref}: {detail[0][:300]}")
    value = result.stdout.strip()
    if not value:
        raise SecretRefError(f"1Password item {ref} is empty")
    return SecretStr(value)


def _bad_ref_message(ref: str) -> str:
    """Describe an invalid reference WITHOUT quoting it: a mistyped ref is often the secret itself."""
    hint = ""
    if ref.startswith("sk_live:"):
        hint = " The value looks like the key itself: put it in an environment variable and reference it as env:NAME."
    return (
        "Invalid secret reference (not shown). It must look like env:NAME, file:/path, "
        "op://vault/item/field, keyring:service/user or prompt:Label." + hint
    )


def resolve_secret(ref: str) -> SecretStr:
    """Resolve a secret reference (env:/file:/op://keyring:/prompt:) to its value."""
    if ref.startswith("op://"):
        return _resolve_onepassword(ref)
    scheme, _, target = ref.partition(":")
    if not target:
        raise SecretRefError(_bad_ref_message(ref))
    match scheme:
        case "env":
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", target):
                raise SecretRefError(_bad_ref_message(ref))  # not an env var name; may be the secret itself
            value = os.environ.get(target)
            if value is None:
                raise SecretRefError(f"Environment variable {target} is not set")
        case "file":
            try:
                value = Path(target).read_text(encoding="utf-8").strip()
            except OSError as error:
                raise SecretRefError(f"Cannot read secret file {target}: {error}") from error
        case "prompt":
            import getpass
            import sys

            if not sys.stdin.isatty():
                raise SecretRefError(f"prompt:{target} needs an interactive terminal")
            value = getpass.getpass(f"{target}: ").strip()
            if not value:
                raise SecretRefError(f"No value entered for {target}")
        case "keyring":
            try:
                import keyring  # optional dependency, local mode only
            except ImportError as error:
                raise SecretRefError("keyring: references need the 'keyring' package installed") from error
            service, _, user = target.partition("/")
            value = keyring.get_password(service, user)
            if value is None:
                raise SecretRefError(f"No keychain entry for service={service} user={user}")
        case _:
            raise SecretRefError(_bad_ref_message(ref))
    return SecretStr(value)


def check_mcp_destination(config: McpConfig) -> None:
    """Refuse to send the MCP key to a host that is not Iru's (call BEFORE resolving the secret)."""
    if not config.allow_custom_host and not is_iru_host(config.url):
        host = urlsplit(config.url).hostname or "?"
        raise ConfigError(
            f"MCP url host '{host}' is not an Iru host (*.iru.com, *.kandji.io), so the MCP key will not be sent "
            "there. Check the url in your config; for a proxy you control set 'allow_custom_host: true'."
        )


class _Strict(BaseModel):
    """Config sections reject keys they do not know. Without this a misplaced or misspelt setting (for example
    ``iructl.enabled: true``, which YAML reads as one key with a dot) is silently ignored."""

    model_config = ConfigDict(extra="forbid")


class McpConfig(_Strict):
    """Read-only live-state access through the Iru MCP server."""

    url: str = Field(description="https://<tenant>.connect.iru.com/mcp-server/connector/kandji/tools")
    profile_id: str = Field(description="X-MCP-Profile header value")
    api_key_ref: str = Field(description="Secret ref for X-API-Key (value includes the sk_live: prefix)")
    # How to enforce read-only use of the MCP server:
    #   mapped (default)  every tool in the tool map must be read-only; the client calls nothing else.
    #                     Use with Iru, which lists every tool whatever the token's permissions.
    #   all               refuse to run if the server lists ANY write-capable tool (servers that
    #                     filter their tool list by token permission).
    #   warn              log write-capable mapped tools but continue (not recommended).
    readonly_enforcement: Literal["mapped", "all", "warn"] = "mapped"
    # The key is only ever sent to Iru hosts (iru.com, kandji.io). Set this for a proxy or test double you control.
    allow_custom_host: bool = False

    @field_validator("readonly_enforcement", mode="before")
    @classmethod
    def legacy_block(cls, v: str) -> str:
        return "all" if v == "block" else v

    @field_validator("url")
    @classmethod
    def https_only(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("MCP url must use https")
        return v


class IructlConfig(_Strict):
    """Write access used only by the remediator."""

    tenant_url: str = Field(description="https://<tenant>.api.iru.com")
    token_ref: str = Field(description="Secret ref for the iructl API token")
    enabled: bool = Field(default=False, description="Allow remediation (writes to the tenant). Off unless set.")

    @field_validator("tenant_url")
    @classmethod
    def https_iru_host(cls, v: str) -> str:
        # The write token is sent to this URL, so it must be an Iru API host (no proxy opt-out for writes).
        if not v.startswith("https://") or not is_iru_host(v):
            raise ValueError("iructl tenant_url must be an https URL on an Iru host (*.iru.com, *.kandji.io)")
        return v


_GIT_URL = re.compile(
    r"(?:https://|ssh://)[A-Za-z0-9][^\s\x00-\x1f]*|[\w.-]+@[A-Za-z0-9][\w.-]*:[^\s\x00-\x1f-][^\s\x00-\x1f]*"
)
_GIT_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")


class RepoConfig(_Strict):
    """Where the config-as-code repository lives."""

    path: Path | None = Field(default=None, description="Local checkout of the iructl repo")
    git_url: str | None = Field(default=None, description="Clone URL (server mode)")
    branch: str = "main"
    subdir: str = Field(default="", description="iructl repo root inside the git repo, if not the top level")

    @field_validator("git_url")
    @classmethod
    def safe_git_url(cls, v: str | None) -> str | None:
        # Only plain https/ssh remotes: no option-like values, no remote helpers ("ext::cmd"), no local transports.
        if v is not None and not _GIT_URL.fullmatch(v):
            raise ValueError("git_url must be an https:// or ssh:// URL, or user@host:path")
        return v

    @field_validator("branch")
    @classmethod
    def safe_branch(cls, v: str) -> str:
        if not _GIT_REF.fullmatch(v) or ".." in v or v.endswith((".lock", "/", ".")):
            raise ValueError("branch must be a plain branch name (letters, digits, . _ - /; not starting with '-')")
        return v

    @field_validator("subdir")
    @classmethod
    def subdir_stays_inside(cls, v: str) -> str:
        parts = Path(v).parts
        if Path(v).is_absolute() or ".." in parts:
            raise ValueError("subdir must be a relative path inside the repository (no '..')")
        return v

    @model_validator(mode="after")
    def one_source(self) -> RepoConfig:
        if self.path is None and self.git_url is None:
            raise ValueError("repo needs either 'path' or 'git_url'")
        return self


class GithubConfig(_Strict):
    """PR-mode integration."""

    repository: str = Field(description="owner/name")
    token_ref: str
    workflow: str = "iru-remediate.yml"
    base_branch: str = "main"


class TenantConfig(_Strict):
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")
    environment: str = "dev"
    mcp: McpConfig
    iructl: IructlConfig
    repo: RepoConfig
    approval: ApprovalMode = ApprovalMode.DIRECT
    github: GithubConfig | None = None
    preview: bool = Field(default=False, description="Enable iructl preview features (Blueprint assignment)")
    resources: list[ResourceType] = Field(default_factory=lambda: list(ResourceType))
    rate_budget_per_hour: int = Field(default=1000, ge=10, le=10_000)
    tool_map: Path | None = Field(default=None, description="Override the default MCP tool map file")

    @model_validator(mode="before")
    @classmethod
    def warn_unimplemented(cls, data: object) -> object:
        if isinstance(data, dict) and "scan_interval_minutes" in data:
            if data["scan_interval_minutes"]:
                log.warning(
                    "tenant %s: scan_interval_minutes has no effect (scheduled scans are not implemented); "
                    "scans only run on demand",
                    data.get("name", "?"),
                )
            data = {k: v for k, v in data.items() if k != "scan_interval_minutes"}
        return data

    @model_validator(mode="after")
    def pr_mode_needs_github(self) -> TenantConfig:
        if self.approval is ApprovalMode.PULL_REQUEST and self.github is None:
            raise ValueError(f"tenant {self.name}: approval=pull_request requires a 'github' section")
        return self


class OidcConfig(_Strict):
    issuer: str
    client_id: str
    client_secret_ref: str
    roles_claim: str = "groups"
    role_map: dict[str, Literal["viewer", "operator", "admin"]] = Field(default_factory=dict)


class Settings(_Strict):
    mode: Mode = Mode.LOCAL
    host: str = "127.0.0.1"
    port: int = 8765
    database_url: str = "sqlite:///./stray-control.db"
    data_dir: Path = Path("./.stray-control")
    scan_retention: int = Field(default=200, ge=0, description="Scans kept per tenant (oldest pruned); 0 keeps all")
    tool_map: Path = Field(default_factory=lambda: _default_tool_map())
    oidc: OidcConfig | None = None
    tenants: list[TenantConfig] = Field(default_factory=list)
    _source: Path | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def server_mode_requirements(self) -> Settings:
        if self.mode is Mode.SERVER and self.oidc is None:
            raise ValueError("mode=server requires an 'oidc' section")
        names = [t.name for t in self.tenants]
        if len(names) != len(set(names)):
            raise ValueError("tenant names must be unique")
        return self

    def tenant(self, name: str) -> TenantConfig:
        for tenant in self.tenants:
            if tenant.name == name:
                return tenant
        source = f" in {self._source}" if self._source else " (no config file was loaded)"
        known = ", ".join(t.name for t in self.tenants) or "none"
        raise ConfigError(f"Unknown tenant '{name}'{source}. Configured tenants: {known}")


def _default_tool_map() -> Path:
    # Shipped inside the package so a wheel install works on its own.
    return Path(__file__).resolve().parent / "mcp_tool_map.yaml"


_ENV_OVERRIDES = {"mode", "host", "port", "database_url", "data_dir", "tool_map"}


def describe_errors(error: ValidationError) -> str:
    """One line per problem: where it is and what is wrong. Values are left out on purpose, because a secret
    pasted under the wrong key would otherwise be printed to the terminal."""
    lines: list[str] = []
    for item in error.errors(include_url=False, include_input=False):
        where = ".".join(str(part) for part in item["loc"]) or "(top level)"
        line = f"  {where}: {item['msg']}"
        key = str(item["loc"][-1]) if item["loc"] else ""
        if item["type"] == "extra_forbidden" and "." in key:
            parent, _, child = key.partition(".")
            line += (
                f". '{key}' is one key containing a dot; YAML nests with indentation: a '{parent}:' line, then "
                f"'{child}:' indented beneath it"
            )
        elif item["type"] == "extra_forbidden":
            line += ". Check the spelling and the indentation (is it under the right section?)"
        lines.append(line)
    return "\n".join(lines)


def load_settings(path: Path | None = None) -> Settings:
    """Load settings from YAML, then apply STRAYCTL_* environment overrides."""
    explicit = path is not None or "STRAYCTL_CONFIG" in os.environ
    from_cwd = not explicit
    path = (path or Path(os.environ.get("STRAYCTL_CONFIG", "strayctl.yaml"))).expanduser()
    data: dict = {}
    if path.exists():
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as error:
            raise ConfigError(f"{path} is not valid YAML: {error}") from error
        if not isinstance(data, dict):
            raise ConfigError(f"{path} must contain YAML settings (a mapping), not {type(data).__name__}")
    elif explicit:
        raise ConfigError(f"Config file not found: {path.resolve()} (current folder: {Path.cwd()})")
    for key in _ENV_OVERRIDES:
        env_value = os.environ.get(f"STRAYCTL_{key.upper()}")
        if env_value:
            data[key] = env_value
    try:
        settings = Settings.model_validate(data)
    except ValidationError as error:
        raise ConfigError(f"{path} has invalid settings:\n{describe_errors(error)}") from error
    settings._source = path.resolve() if path.exists() else None
    if from_cwd and settings._source is not None:
        # A config decides where secrets are read from and sent, so make an implicit pick-up visible.
        log.warning("Using %s (found in the current folder). Pass --config to choose another.", settings._source)
    return settings
