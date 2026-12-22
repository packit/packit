# Copyright Contributors to the Packit project.
# SPDX-License-Identifier: MIT

import re

from packaging.version import InvalidVersion, parse

# Upstream release strings may use a hyphen for prerelease suffixes; Packit
# can normalize those before writing the final RPM Version field. Macro syntax
# is deliberately excluded.
_SAFE_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+~^-]*$")


def validate_version(version: str) -> None:
    """Validate a user-supplied version before macro expansion.

    This validates the safe input grammar used by upstream release strings. A
    prerelease hyphen may be normalized before the value is written to RPM's
    Version field. RPM macro delimiters, shell syntax, Lua syntax, whitespace,
    and control characters are excluded by the allowlist.

    Raises:
        ValueError: If ``version`` is not a non-empty safe version string.
    """
    if not isinstance(version, str) or not _SAFE_VERSION_RE.fullmatch(version):
        raise ValueError(f"Invalid user-supplied version string: {version!r}")


def compare_versions(a: str, b: str) -> int:
    """
    Parses and compares two versions.

    Args:
        a: Version A.
        b: Version B.

    Returns:
        Positive number if A > B, negative number if A < B, zero if they are equal.
    """
    try:
        v_a = parse(a)
    except InvalidVersion:
        v_a = None
    try:
        v_b = parse(b)
    except InvalidVersion:
        v_b = None
    if v_a is None:
        return -1 if v_b is not None else (a > b) - (a < b)
    if v_b is None:
        return 1
    return (v_a > v_b) - (v_a < v_b)
