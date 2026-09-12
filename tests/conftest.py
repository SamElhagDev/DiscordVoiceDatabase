"""Shared test setup: import path, and a guard against touching live data."""

import builtins
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402  — needs the path insert above

# CI runs the suite on the deploy server, where these resolve to the live bot's
# directories. Nothing in tests/ should go near them.
_PROTECTED = (
    os.path.abspath(os.path.dirname(config.DB_PATH)),
    os.path.abspath(config.RECORDINGS_PATH),
    os.path.abspath(config.CLIPS_PATH),
)


def _is_live_data(path) -> bool:
    try:
        resolved = os.path.abspath(os.fspath(path))
    except TypeError:
        return False  # file descriptor, not a path
    return any(resolved == p or resolved.startswith(p + os.sep) for p in _PROTECTED)


@pytest.fixture(autouse=True)
def block_live_data(monkeypatch):
    """Fail any test that opens, creates, or deletes something under the bot's
    configured data paths. Use tmp_path instead."""
    def guard(real, name):
        def wrapper(path, *args, **kwargs):
            if _is_live_data(path):
                raise AssertionError(
                    f"{name}() touched live bot data: {path}\n"
                    f"Tests must use tmp_path, never the configured data paths."
                )
            return real(path, *args, **kwargs)
        return wrapper

    for module, attr in (
        (builtins, "open"),
        (sqlite3, "connect"),
        (os, "makedirs"),
        (os, "remove"),
        (os, "rmdir"),
    ):
        real = getattr(module, attr)
        monkeypatch.setattr(module, attr, guard(real, attr))
