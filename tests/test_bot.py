"""The bot entry point: logging, schema init, cog loading, error replies, and main()."""

import asyncio
import importlib
import inspect
import logging
import sqlite3
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiosqlite
import discord
import pytest
from discord.ext import commands

import config


def _import_bot():
    """Import bot.py without its import-time side effects: no directories created
    and no handler writing into the real logs/ directory."""
    sys.modules.pop("bot", None)
    with patch.object(config, "ensure_directories"), \
            patch("logging.handlers.RotatingFileHandler", return_value=logging.NullHandler()):
        module = importlib.import_module("bot")
    # Keep test output quiet: drop the console handler bot.py attached.
    module.logger.removeHandler(module.console_handler)
    return module


bot_mod = _import_bot()


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def bot():
    return bot_mod.DiscordBot()


def _ctx(guild=True):
    ctx = MagicMock()
    ctx.send = AsyncMock()
    ctx.guild = SimpleNamespace(name="Guild", id=1) if guild else None
    ctx.author = MagicMock(id=2)
    ctx.author.__str__.return_value = "alice"
    ctx.command = SimpleNamespace(qualified_name="clip sub")
    return ctx


def _sent_embed(ctx):
    return ctx.send.await_args.kwargs["embed"]


class TestLoggingFormatter:
    def test_known_levels_use_their_cached_colour(self):
        fmt = bot_mod.LoggingFormatter()
        record = logging.LogRecord("x", logging.ERROR, __file__, 1, "boom", None, None)
        out = fmt.format(record)
        assert "boom" in out and bot_mod.LoggingFormatter.red in out

    def test_unexpected_level_gets_a_formatter_cached_on_first_use(self):
        fmt = bot_mod.LoggingFormatter()
        record = logging.LogRecord("x", 25, __file__, 1, "custom", None, None)
        assert "custom" in fmt.format(record)
        assert 25 in fmt._formatters


class TestSchemaInit:
    def test_fresh_database_gets_the_schema_and_skips_the_migration(self, bot, tmp_path):
        async def _go():
            conn = await aiosqlite.connect(str(tmp_path / "db.sqlite"))
            try:
                await bot._init_schema(conn)
                async with conn.execute("SELECT name FROM sqlite_master WHERE type='table'") as cur:
                    return {r[0] for r in await cur.fetchall()}
            finally:
                await conn.close()

        assert {"consent", "segments", "favorites"} <= run(_go())

    def test_migration_runs_on_an_old_database(self, bot, tmp_path, caplog):
        caplog.set_level(logging.INFO, logger="discord_bot")
        path = tmp_path / "old.sqlite"
        with sqlite3.connect(str(path)) as old:
            old.execute(
                "CREATE TABLE segments (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL,"
                " channel_id INTEGER NOT NULL, user_id INTEGER NOT NULL, start_ts REAL NOT NULL,"
                " end_ts REAL, file_path TEXT NOT NULL, file_size INTEGER DEFAULT 0)"
            )

        async def _go():
            conn = await aiosqlite.connect(str(path))
            try:
                await bot._init_schema(conn)
            finally:
                await conn.close()

        run(_go())
        assert "Applied migration" in caplog.text

    def test_unexpected_migration_error_is_a_warning(self, bot, caplog):
        conn = MagicMock()
        conn.executescript = AsyncMock()
        conn.commit = AsyncMock()
        conn.execute = AsyncMock(side_effect=sqlite3.OperationalError("disk I/O error"))

        run(bot._init_schema(conn))

        assert "Migration failed" in caplog.text


class TestLifecycle:
    def test_load_cogs_loads_each_extension_and_reports_failures(self, bot, caplog):
        caplog.set_level(logging.INFO, logger="discord_bot")
        loaded = []

        async def fake_load(name):
            loaded.append(name)
            if name == "cogs.owner":
                raise RuntimeError("bad cog")

        bot.load_extension = fake_load
        run(bot.load_cogs())

        assert set(loaded) == {"cogs.general", "cogs.owner", "cogs.voicedatabase"}
        assert "Failed to load extension owner" in caplog.text

    def test_setup_hook_opens_the_database_and_starts_everything(self, bot, tmp_path, monkeypatch):
        bot._connection.user = SimpleNamespace(name="TestBot")
        db_file = str(tmp_path / "live.sqlite")
        real_connect = aiosqlite.connect
        monkeypatch.setattr(bot_mod.aiosqlite, "connect", lambda path: real_connect(db_file))
        bot.load_cogs = AsyncMock()
        start = MagicMock()
        monkeypatch.setattr(bot.status_task, "start", start)

        async def _go():
            await bot.setup_hook()
            db = bot.database
            await db.close()
            return db

        assert run(_go()) is not None
        bot.load_cogs.assert_awaited_once()
        start.assert_called_once()

    def test_close_closes_the_database_once(self, bot, monkeypatch):
        database = AsyncMock()
        bot.database = database
        monkeypatch.setattr(commands.Bot, "close", AsyncMock())

        run(bot.close())
        run(bot.close())

        database.close.assert_awaited_once()
        assert bot.database is None

    def test_status_task_sets_a_presence(self, bot):
        bot.change_presence = AsyncMock()
        run(bot.status_task.coro(bot))
        activity = bot.change_presence.await_args.kwargs["activity"]
        assert isinstance(activity, discord.Game)

    def test_status_task_waits_for_ready(self, bot):
        bot.wait_until_ready = AsyncMock()
        run(bot.before_status_task())
        bot.wait_until_ready.assert_awaited_once()


class TestMessages:
    def test_bots_are_ignored(self, bot):
        bot.process_commands = AsyncMock()
        run(bot.on_message(SimpleNamespace(author=SimpleNamespace(bot=True))))
        bot.process_commands.assert_not_awaited()

    def test_people_are_processed(self, bot):
        bot.process_commands = AsyncMock()
        message = SimpleNamespace(author=SimpleNamespace(bot=False))
        run(bot.on_message(message))
        bot.process_commands.assert_awaited_once_with(message)

    @pytest.mark.parametrize("in_guild, expected", [(True, "in Guild"), (False, "in DMs")])
    def test_completion_is_logged(self, bot, caplog, in_guild, expected):
        caplog.set_level(logging.INFO, logger="discord_bot")
        run(bot.on_command_completion(_ctx(guild=in_guild)))
        assert "Executed clip command" in caplog.text and expected in caplog.text


class TestCommandErrors:
    def test_cooldown(self, bot):
        ctx = _ctx()
        error = commands.CommandOnCooldown(commands.Cooldown(1, 60), 3725.0, commands.BucketType.user)
        run(bot.on_command_error(ctx, error))
        assert "1 hours 2 minutes 5 seconds" in _sent_embed(ctx).description

    @pytest.mark.parametrize("in_guild", [True, False])
    def test_not_owner(self, bot, caplog, in_guild):
        ctx = _ctx(guild=in_guild)
        run(bot.on_command_error(ctx, commands.NotOwner()))
        assert "not the owner" in _sent_embed(ctx).description
        assert "owner only command" in caplog.text

    def test_missing_permissions(self, bot):
        ctx = _ctx()
        run(bot.on_command_error(ctx, commands.MissingPermissions(["manage_guild"])))
        assert "You are missing the permission(s) `manage_guild`" in _sent_embed(ctx).description

    def test_bot_missing_permissions(self, bot):
        ctx = _ctx()
        run(bot.on_command_error(ctx, commands.BotMissingPermissions(["connect"])))
        assert "I am missing the permission(s) `connect`" in _sent_embed(ctx).description

    def test_missing_argument(self, bot):
        ctx = _ctx()
        param = commands.Parameter("user", inspect.Parameter.POSITIONAL_OR_KEYWORD)
        run(bot.on_command_error(ctx, commands.MissingRequiredArgument(param)))
        assert "User is a required argument" in _sent_embed(ctx).description

    @pytest.mark.parametrize("error", [commands.CommandNotFound(), commands.CheckFailure()])
    def test_silently_ignored(self, bot, error):
        ctx = _ctx()
        run(bot.on_command_error(ctx, error))
        ctx.send.assert_not_awaited()

    def test_invoke_error_is_reported_and_logged(self, bot, caplog):
        ctx = _ctx()
        run(bot.on_command_error(ctx, commands.CommandInvokeError(ValueError("bad value"))))
        assert "ValueError: bad value" in _sent_embed(ctx).description
        assert "raised an exception" in caplog.text

    def test_anything_else_is_re_raised(self, bot):
        with pytest.raises(commands.BadArgument):
            run(bot.on_command_error(_ctx(), commands.BadArgument("nope")))


class TestMain:
    def test_missing_token_exits_with_a_hint(self, monkeypatch):
        monkeypatch.setattr(bot_mod, "TOKEN", "")
        with pytest.raises(SystemExit, match="DiscordVoiceDatabase_TOKEN is not set"):
            bot_mod.main()

    def test_runs_the_bot_with_a_capped_backoff(self, monkeypatch):
        monkeypatch.setattr(bot_mod, "TOKEN", "secret")
        fake_bot = MagicMock()
        monkeypatch.setattr(bot_mod, "DiscordBot", MagicMock(return_value=fake_bot))
        cap = MagicMock()
        monkeypatch.setattr(bot_mod, "cap_reconnect_backoff", cap)

        bot_mod.main()

        cap.assert_called_once_with(max_exp=5)
        fake_bot.run.assert_called_once_with("secret")
