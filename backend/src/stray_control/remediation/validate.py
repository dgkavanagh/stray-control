"""Validation of everything that reaches an ``iructl`` command line.

Item IDs come from the tenant and paths from a repository, so both are untrusted data. The runner accepts
only values that pass these checks and builds the command from them; nothing from a stored finding is used as is.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from iructl.repository import MemberBase

from ..repo.reader import unsafe_links


class InvalidRemediationInput(ValueError):
    """A value that must not reach an iructl subprocess."""


def canonical_item_id(value: object) -> str:
    """Return the item ID as a canonical lowercase UUID, or raise.

    ``uuid.UUID`` alone is too lenient (it accepts braces, a ``urn:uuid:`` prefix and no hyphens), so the text
    must already be in canonical form. That also rules out leading dashes, whitespace and NUL bytes.
    """
    if not isinstance(value, str):
        raise InvalidRemediationInput("item id must be text")
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        raise InvalidRemediationInput("item id is not a UUID") from None
    if value != str(parsed):
        raise InvalidRemediationInput("item id is not a canonical lowercase UUID")
    return value


def member_directory(root: Path, member: MemberBase, type_directory: str) -> Path:
    """The member's own folder, proven to be a real directory inside ``<root>/<type_directory>``.

    The path comes from iructl's own view of the repository, never from stored finding data. It is returned
    absolute and resolved, so it cannot start with ``-`` and be read as an option.
    """
    base = (root / type_directory).resolve()
    try:
        folder = member.info_path.parent
    except TypeError:
        raise InvalidRemediationInput("the item has no folder in the repository") from None
    if folder.is_symlink():
        raise InvalidRemediationInput("the item folder is a symlink")
    resolved = folder.resolve()
    if resolved == base or not resolved.is_relative_to(base):
        raise InvalidRemediationInput("the item folder is not inside the repository")
    if not resolved.is_dir():
        raise InvalidRemediationInput("the item folder does not exist")
    if problems := unsafe_links(resolved, root):
        raise InvalidRemediationInput(f"the item folder is unsafe: {problems[0]}")
    return resolved
