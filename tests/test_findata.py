"""Tests for the findata package."""

import findata


def test_version() -> None:
    """The package exposes its current version."""
    assert findata.__version__ == "0.1.0"
