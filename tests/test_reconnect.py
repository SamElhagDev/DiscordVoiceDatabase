"""The reconnect-backoff cap, and its fallback when discord.py internals change."""

import discord.backoff
import discord.client

from utils.reconnect import cap_reconnect_backoff


def test_cap_replaces_the_client_backoff(monkeypatch):
    monkeypatch.setattr(discord.client, "ExponentialBackoff", discord.client.ExponentialBackoff)

    cap_reconnect_backoff(max_exp=4)

    patched = discord.client.ExponentialBackoff
    assert patched is not discord.backoff.ExponentialBackoff
    assert issubclass(patched, discord.backoff.ExponentialBackoff)
    assert patched()._max == 4


def test_changed_internals_leave_the_stock_backoff(monkeypatch, caplog):
    original = discord.client.ExponentialBackoff
    monkeypatch.setattr(discord.client, "ExponentialBackoff", original)

    class _NoMax:
        """A backoff whose __init__ no longer takes the arguments we pass."""

        def __init__(self):
            pass

    monkeypatch.setattr(discord.backoff, "ExponentialBackoff", _NoMax)

    cap_reconnect_backoff(max_exp=5)

    assert discord.client.ExponentialBackoff is original
    assert "Could not cap reconnect backoff" in caplog.text


def test_cap_that_does_not_take_effect_is_rejected(monkeypatch, caplog):
    original = discord.client.ExponentialBackoff
    monkeypatch.setattr(discord.client, "ExponentialBackoff", original)

    class _OverwritesMax:
        """Takes the right arguments but recomputes _max after our assignment."""

        def __init__(self, base=1, *, integral=False):
            pass

        def __setattr__(self, name, value):
            object.__setattr__(self, name, 99 if name == "_max" else value)

    monkeypatch.setattr(discord.backoff, "ExponentialBackoff", _OverwritesMax)

    cap_reconnect_backoff(max_exp=5)

    assert discord.client.ExponentialBackoff is original
    assert "did not take effect" in caplog.text
