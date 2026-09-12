import logging

import discord
from discord import app_commands
from discord.ext import commands
from discord.ext.commands import Context

logger = logging.getLogger("discord_bot")


_OK = 0xBEBEFE
_ERR = 0xE02B2B


class Owner(commands.Cog, name="owner"):
    def __init__(self, bot) -> None:
        self.bot = bot

    @staticmethod
    async def _reply(context: Context, description: str, color: int) -> None:
        await context.send(embed=discord.Embed(description=description, color=color))

    async def _sync_scoped(self, context: Context, scope: str, *, clear: bool) -> None:
        """Shared body for !sync and !unsync."""
        if scope not in ("global", "guild"):
            await self._reply(context, "The scope must be `global` or `guild`.", _ERR)
            return

        guild = None if scope == "global" else context.guild
        if clear:
            context.bot.tree.clear_commands(guild=guild)
        elif guild is not None:
            context.bot.tree.copy_global_to(guild=guild)
        await context.bot.tree.sync(guild=guild)

        verb = "unsynchronized" if clear else "synchronized"
        where = "globally" if guild is None else "in this guild"
        await self._reply(context, f"Slash commands have been {verb} {where}.", _OK)

    async def _extension_action(self, context: Context, cog: str, verb: str, action) -> None:
        """Shared body for !load / !unload / !reload."""
        try:
            await action(f"cogs.{cog}")
        except Exception as e:
            logger.error(f"Failed to {verb} cog '{cog}': {e}", exc_info=True)
            await self._reply(
                context,
                f"Could not {verb} the `{cog}` cog: `{type(e).__name__}: {e}`",
                _ERR,
            )
            return
        await self._reply(context, f"Successfully {verb}ed the `{cog}` cog.", _OK)

    # Prefix-only: a slash command that edits the command tree can't bootstrap itself.
    @commands.command(
        name="sync",
        description="Synchronizes the slash commands.",
    )
    @commands.is_owner()
    async def sync(self, context: Context, scope: str) -> None:
        await self._sync_scoped(context, scope, clear=False)

    @commands.command(
        name="unsync",
        description="Unsynchronizes the slash commands.",
    )
    @commands.is_owner()
    async def unsync(self, context: Context, scope: str) -> None:
        await self._sync_scoped(context, scope, clear=True)

    @commands.hybrid_command(
        name="load",
        description="Load a cog.",
    )
    @app_commands.describe(cog="The name of the cog to load")
    @commands.is_owner()
    async def load(self, context: Context, cog: str) -> None:
        await self._extension_action(context, cog, "load", self.bot.load_extension)

    @commands.hybrid_command(
        name="unload",
        description="Unloads a cog.",
    )
    @app_commands.describe(cog="The name of the cog to unload")
    @commands.is_owner()
    async def unload(self, context: Context, cog: str) -> None:
        await self._extension_action(context, cog, "unload", self.bot.unload_extension)

    @commands.hybrid_command(
        name="reload",
        description="Reloads a cog.",
    )
    @app_commands.describe(cog="The name of the cog to reload")
    @commands.is_owner()
    async def reload(self, context: Context, cog: str) -> None:
        await self._extension_action(context, cog, "reload", self.bot.reload_extension)

    @commands.hybrid_command(
        name="shutdown",
        description="Make the bot shutdown.",
    )
    @commands.is_owner()
    async def shutdown(self, context: Context) -> None:
        await self._reply(context, "Shutting down. Bye! :wave:", _OK)
        await self.bot.close()


async def setup(bot) -> None:
    await bot.add_cog(Owner(bot))
