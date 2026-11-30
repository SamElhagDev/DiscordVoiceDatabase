"""The help/ping and owner cogs, against a fake bot."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from cogs import general as general_mod
from cogs import owner as owner_mod
from cogs.general import General
from cogs.owner import Owner
from cogs.voicedatabase import VoiceDatabase


def run(coro):
    return asyncio.run(coro)


def _ctx():
    ctx = MagicMock()
    ctx.send = AsyncMock()
    ctx.guild = SimpleNamespace(id=1)
    ctx.author = SimpleNamespace(id=2)
    ctx.bot.tree.sync = AsyncMock()
    return ctx


def _bot(is_owner=True):
    bot = MagicMock()
    bot.bot_prefix = "!"
    bot.version = "9.9.9"
    bot.latency = 0.0427
    bot.is_owner = AsyncMock(return_value=is_owner)
    cogs = {"general": General(bot), "owner": Owner(bot), "voicedatabase": VoiceDatabase(bot)}
    bot.get_cog = cogs.get
    return bot, cogs


def _embed(ctx):
    return ctx.send.await_args.kwargs["embed"]


class TestHelp:
    def test_owner_sees_every_section(self):
        bot, cogs = _bot(is_owner=True)
        ctx = _ctx()

        run(cogs["general"].help.callback(cogs["general"], ctx))

        embed = _embed(ctx)
        names = [f.name for f in embed.fields]
        assert "👑  Owner" in names and "🔧  General" in names and "⭐  Favorites" in names
        assert "v9.9.9" in embed.footer.text
        recording = next(f.value for f in embed.fields if "Recording" in f.name)
        assert "`!record`" in recording and "*Start recording*" in recording

    def test_others_do_not_see_owner_commands(self):
        bot, cogs = _bot(is_owner=False)
        ctx = _ctx()

        run(cogs["general"].help.callback(cogs["general"], ctx))

        assert all("Owner" not in f.name for f in _embed(ctx).fields)

    def test_missing_cogs_are_skipped(self):
        bot = MagicMock()
        bot.bot_prefix = "!"
        bot.is_owner = AsyncMock(return_value=True)
        bot.get_cog = lambda name: None
        ctx = _ctx()

        run(General(bot).help.callback(General(bot), ctx))

        assert _embed(ctx).fields == []

    def test_unknown_command_falls_back_to_its_own_description(self):
        cmd = SimpleNamespace(description="First line\nmore", signature="<x>")
        assert general_mod._fmt_line("!", "brandnew", cmd) == "•  `!brandnew <x>`\n*First line*"

    def test_ping_reports_latency_in_ms(self):
        bot, cogs = _bot()
        ctx = _ctx()
        run(cogs["general"].ping.callback(cogs["general"], ctx))
        assert "43ms" in _embed(ctx).description

    def test_setup_registers_the_cog(self):
        bot = MagicMock()
        bot.add_cog = AsyncMock()
        run(general_mod.setup(bot))
        assert isinstance(bot.add_cog.await_args.args[0], General)


class TestOwner:
    @pytest.mark.parametrize("command, clear", [("sync", False), ("unsync", True)])
    def test_bad_scope_is_rejected(self, command, clear):
        bot, cogs = _bot()
        ctx = _ctx()
        cog = cogs["owner"]
        run(getattr(cog, command).callback(cog, ctx, "everywhere"))
        assert "must be `global` or `guild`" in _embed(ctx).description
        ctx.bot.tree.sync.assert_not_awaited()

    def test_global_sync(self):
        bot, cogs = _bot()
        ctx = _ctx()
        run(cogs["owner"].sync.callback(cogs["owner"], ctx, "global"))
        ctx.bot.tree.sync.assert_awaited_once_with(guild=None)
        ctx.bot.tree.copy_global_to.assert_not_called()
        assert "synchronized globally" in _embed(ctx).description

    def test_guild_sync_copies_globals_first(self):
        bot, cogs = _bot()
        ctx = _ctx()
        run(cogs["owner"].sync.callback(cogs["owner"], ctx, "guild"))
        ctx.bot.tree.copy_global_to.assert_called_once_with(guild=ctx.guild)
        assert "synchronized in this guild" in _embed(ctx).description

    def test_unsync_clears_then_syncs(self):
        bot, cogs = _bot()
        ctx = _ctx()
        run(cogs["owner"].unsync.callback(cogs["owner"], ctx, "guild"))
        ctx.bot.tree.clear_commands.assert_called_once_with(guild=ctx.guild)
        assert "unsynchronized in this guild" in _embed(ctx).description

    @pytest.mark.parametrize("command, attr", [
        ("load", "load_extension"),
        ("unload", "unload_extension"),
        ("reload", "reload_extension"),
    ])
    def test_extension_commands(self, command, attr):
        bot, cogs = _bot()
        setattr(bot, attr, AsyncMock())
        ctx = _ctx()
        cog = cogs["owner"]

        run(getattr(cog, command).callback(cog, ctx, "general"))

        getattr(bot, attr).assert_awaited_once_with("cogs.general")
        assert f"Successfully {command}ed the `general` cog." == _embed(ctx).description

    def test_extension_failure_is_reported(self, caplog):
        bot, cogs = _bot()
        bot.load_extension = AsyncMock(side_effect=ImportError("no such module"))
        ctx = _ctx()

        run(cogs["owner"].load.callback(cogs["owner"], ctx, "missing"))

        assert "Could not load the `missing` cog: `ImportError: no such module`" == _embed(ctx).description
        assert "Failed to load cog" in caplog.text

    def test_shutdown_replies_then_closes(self):
        bot, cogs = _bot()
        bot.close = AsyncMock()
        ctx = _ctx()
        run(cogs["owner"].shutdown.callback(cogs["owner"], ctx))
        assert "Shutting down" in _embed(ctx).description
        bot.close.assert_awaited_once()

    def test_setup_registers_the_cog(self):
        bot = MagicMock()
        bot.add_cog = AsyncMock()
        run(owner_mod.setup(bot))
        assert isinstance(bot.add_cog.await_args.args[0], Owner)


def test_cogs_without_commands_add_no_empty_sections():
    bot = MagicMock()
    bot.bot_prefix = "!"
    bot.is_owner = AsyncMock(return_value=True)
    empty = SimpleNamespace(get_commands=lambda: [])
    bot.get_cog = lambda name: empty
    ctx = _ctx()

    run(General(bot).help.callback(General(bot), ctx))

    assert _embed(ctx).fields == []
