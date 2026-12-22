# Copyright Contributors to the Packit project.
# SPDX-License-Identifier: MIT

import pytest

from packit.utils.versions import compare_versions, validate_version


@pytest.mark.parametrize(
    "a, b, result",
    [
        ("1.0", "1.0", 0),
        ("1.0", "2.0", -1),
        ("2.0", "1.0", 1),
        ("invalid", "invalid", 0),
        ("", "invalid", -1),
        ("invalid", "0.0", -1),
        ("0.0", "", 1),
    ],
)
def test_compare_versions(a, b, result):
    if result == 0:
        assert compare_versions(a, b) == result
    else:
        assert compare_versions(a, b) / result > 0


@pytest.mark.parametrize(
    "version",
    [
        "1.2.3",
        "2.14.0-beta3",
        "2026.11.27+git1~rc2",
        "v1.0",
    ],
)
def test_validate_version_accepts_safe_versions(version):
    validate_version(version)


@pytest.mark.parametrize(
    "version",
    [
        "",
        "1.0 %{lua:print(1)}",
        "9999%{expand:%(id)}",
        "1;id",
        "1\n2",
        "1$(id)",
        "1!2.0",
    ],
)
def test_validate_version_rejects_unsafe_versions(version):
    with pytest.raises(ValueError):
        validate_version(version)
