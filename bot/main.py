"""Entry point for the Advanced Discord Server Moderation Bot."""

from __future__ import annotations

import asyncio
import glob
import logging
import sys
from pathlib import Path

# Ensure bot/ directory is on sys.path when invoked from project root or bot/
BOT_DIR = Path(__file__).resolve().parent
ROOT_DIR = BOT_DIR.parent

try:
    import discord  # noqa: F401
except ImportError:
    for base in (ROOT_DIR, ROOT_DIR.parent, BOT_DIR, Path.home() / ".local"):
        for site_dir in glob.glob(str(base / ".venv" / "lib" / "python*" / "site-packages")) + glob.glob(
            str(base / "lib" / "python*" / "site-packages")
        ):
            if site_dir not in sys.path:
                sys.path.insert(0, site_dir)

import discord
from discord import app_commands
from discord.ext import commands

if str(BOT_DIR) not in sys.path:
    sys.path.insert(0, str(BOT_DIR))

from config import BotConfig, setup_logging
from database import Database
from services.audit_service import AuditService
from services.automod_service import AutoModService
from services.logging_service import LoggingService
from services.moderation_service import ModerationService
from services.punishment_service import PunishmentService
from utils.checks import StaffPermissionError
from utils.embeds import error_embed

COGS = [
    "cogs.ban",
    "cogs.kick",
    "cogs.timeout",
    "cogs.warnings",
    "cogs.purge",
    "cogs.automod",
    "cogs.logs",
    "cogs.information",
    "cogs.configuration",
    "cogs.appeals",
    "cogs.audit",
    "cogs.modlogs",
    "cogs.tickets",
    "cogs.community",
    "cogs.leveling",
    "cogs.music",
]


class ModerationBot(commands.Bot):
    """Custom discord.py Bot with persistent SQLite and moderation services."""

    def __init__(self, config: BotConfig) -> None:
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        intents.guilds = True
        intents.moderation = True
        intents.messages = True
        intents.voice_states = True
        intents.reactions = True
        intents.emojis_and_stickers = True
        intents.guild_scheduled_events = True
        intents.integrations = True
        intents.webhooks = True
        intents.auto_moderation_configuration = True
        intents.auto_moderation_execution = True

        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            help_command=None,
        )
        self.config = config
        self.logger = logging.getLogger("modbot")
        self.db = Database(config.database_path)
        self.logging_service = LoggingService(self.db, bot=self)
        self.mod_service = ModerationService(self.db, self.logging_service)
        self.punishment_service = PunishmentService(self.db, self.logging_service)
        self.automod_service = AutoModService()
        self.audit_service = AuditService(self.db)
        self._stale_guild_cleanup_done = False

    @staticmethod
    def _normalize_option_dict(opt: dict) -> tuple:
        nested = tuple(
            ModerationBot._normalize_option_dict(sub)
            for sub in opt.get("options") or ()
        )
        choices = tuple(
            (c.get("name"), c.get("value")) for c in (opt.get("choices") or ())
        )
        return (
            opt.get("name"),
            opt.get("type"),
            opt.get("description") or "",
            bool(opt.get("required", False)),
            opt.get("min_value"),
            opt.get("max_value"),
            opt.get("min_length"),
            opt.get("max_length"),
            bool(opt.get("autocomplete", False)),
            tuple(opt.get("channel_types") or ()),
            choices,
            nested,
        )

    @classmethod
    def _command_signature(cls, payload: dict) -> tuple:
        options = tuple(
            cls._normalize_option_dict(opt) for opt in (payload.get("options") or ())
        )
        return (
            payload.get("name"),
            payload.get("type", 1),
            payload.get("description") or "",
            options,
        )

    def _commands_match(
        self,
        local_commands: list[app_commands.Command | app_commands.Group | app_commands.ContextMenu],
        remote_commands: list[app_commands.AppCommand],
    ) -> bool:
        local_sigs = sorted(
            (self._command_signature(cmd.to_dict(self.tree)) for cmd in local_commands),
            key=lambda s: (s[0] or "", s[1]),
        )
        remote_sigs = sorted(
            (self._command_signature(cmd.to_dict()) for cmd in remote_commands),
            key=lambda s: (s[0] or "", s[1]),
        )
        return local_sigs == remote_sigs

    async def _load_extensions(self) -> tuple[list[str], dict[str, str]]:
        loaded: list[str] = []
        failed: dict[str, str] = {}
        seen_cogs: set[str] = set()

        for cog in COGS:
            if cog in seen_cogs:
                self.logger.warning("Duplicate extension entry skipped in COGS: %s", cog)
                continue
            seen_cogs.add(cog)

            if cog in self.extensions:
                self.logger.warning("Extension already loaded, skipping duplicate load: %s", cog)
                loaded.append(cog)
                continue

            try:
                await self.load_extension(cog)
                loaded.append(cog)
                self.logger.info("Loaded extension: %s", cog)
            except Exception as exc:
                failed[cog] = f"{type(exc).__name__}: {exc}"
                self.logger.exception("Failed to load extension %s: %s", cog, exc)

        self.logger.info(
            "Extension loading summary: %d/%d cogs loaded, %d failed",
            len(loaded),
            len(seen_cogs),
            len(failed),
        )
        if failed:
            self.logger.error("Failed extensions: %s", failed)
        return loaded, failed

    def _audit_and_deduplicate_commands(self) -> dict[str, int]:
        global_cmds = self.tree.get_commands(guild=None)
        seen_top: dict[str, app_commands.Command | app_commands.Group | app_commands.ContextMenu] = {}
        duplicates: list[str] = []
        total_subcommands = 0

        for cmd in list(global_cmds):
            if cmd.name in seen_top:
                duplicates.append(cmd.name)
                self.logger.warning(
                    "Duplicate top-level command detected and removed: /%s", cmd.name
                )
                self.tree.remove_command(cmd.name, type=cmd.type)
                continue
            seen_top[cmd.name] = cmd

            if isinstance(cmd, app_commands.Group):
                seen_subs: set[str] = set()
                for sub in list(cmd.commands):
                    total_subcommands += 1
                    sub_key = f"{cmd.name} {sub.name}"
                    if sub.name in seen_subs:
                        duplicates.append(sub_key)
                        self.logger.warning(
                            "Duplicate subcommand detected and removed: /%s", sub_key
                        )
                        cmd.remove_command(sub.name)
                    else:
                        seen_subs.add(sub.name)

        registered_cmds = self.tree.get_commands(guild=None)
        total_discovered = len(global_cmds) + total_subcommands
        self.logger.info(
            "Command discovery summary: %d top-level commands, %d subcommands (%d total discovered), %d registered locally, %d duplicates detected",
            len(global_cmds),
            total_subcommands,
            total_discovered,
            len(registered_cmds),
            len(duplicates),
        )
        return {
            "top_level": len(registered_cmds),
            "subcommands": total_subcommands,
            "total_discovered": total_discovered,
            "duplicates": len(duplicates),
        }

    async def _sync_commands(self) -> None:
        try:
            if self.config.dev_guild_id:
                guild_obj = discord.Object(id=self.config.dev_guild_id)
                self.tree.copy_global_to(guild=guild_obj)

                # Ensure global commands are cleared when running in guild-only mode
                # so Discord does not show both global and guild copies.
                remote_global = await self.tree.fetch_commands()
                if remote_global:
                    self.logger.info(
                        "Clearing %d global slash commands to prevent duplicates in dev guild %s",
                        len(remote_global),
                        self.config.dev_guild_id,
                    )
                    self.tree.clear_commands(guild=None)
                    await self.tree.sync()

                local_guild = self.tree.get_commands(guild=guild_obj)
                remote_guild = await self.tree.fetch_commands(guild=guild_obj)
                if self._commands_match(local_guild, remote_guild):
                    self.logger.info(
                        "Sync status: up-to-date (%d guild slash commands unchanged for guild %s; skipped API sync)",
                        len(local_guild),
                        self.config.dev_guild_id,
                    )
                else:
                    synced = await self.tree.sync(guild=guild_obj)
                    self.logger.info(
                        "Sync status: synced %d guild slash commands to dev guild %s",
                        len(synced),
                        self.config.dev_guild_id,
                    )
            else:
                local_global = self.tree.get_commands(guild=None)
                remote_global = await self.tree.fetch_commands()
                if self._commands_match(local_global, remote_global):
                    self.logger.info(
                        "Sync status: up-to-date (%d global slash commands unchanged; skipped API sync)",
                        len(local_global),
                    )
                else:
                    synced = await self.tree.sync()
                    self.logger.info(
                        "Sync status: synced %d global slash commands",
                        len(synced),
                    )
        except Exception as exc:
            self.logger.exception("Sync status: failed to synchronize slash commands: %s", exc)

    async def _cleanup_stale_guild_commands(self) -> None:
        """Remove leftover guild-scoped commands when running in global mode."""
        if self.config.dev_guild_id is not None:
            return
        for guild in self.guilds:
            try:
                remote_guild = await self.tree.fetch_commands(guild=guild)
                if remote_guild:
                    self.logger.warning(
                        "Found %d stale guild-scoped commands in guild %s (%s) while running in global mode; clearing stale guild registrations",
                        len(remote_guild),
                        guild.name,
                        guild.id,
                    )
                    self.tree.clear_commands(guild=guild)
                    await self.tree.sync(guild=guild)
            except Exception as exc:
                self.logger.warning(
                    "Could not inspect/clear guild commands for guild %s (%s): %s",
                    guild.name,
                    guild.id,
                    exc,
                )

    async def setup_hook(self) -> None:
        await self.db.connect()
        self.logger.info("Connected to SQLite database at %s", self.config.database_path)

        await self._load_extensions()
        self.tree.on_error = self.on_app_command_error
        self._audit_and_deduplicate_commands()
        await self._sync_commands()

    async def on_ready(self) -> None:
        if self.user:
            self.logger.info("Logged in as %s (ID: %s)", self.user, self.user.id)
        if not self._stale_guild_cleanup_done:
            self._stale_guild_cleanup_done = True
            await self._cleanup_stale_guild_commands()
        await self.change_presence(
            activity=discord.Activity(
                type=discord.ActivityType.watching, name="Server Admin"
            )
        )

    async def on_app_command_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        if isinstance(error, StaffPermissionError):
            embed = error_embed("Access Denied", str(error))
        elif isinstance(error, app_commands.CommandOnCooldown):
            embed = error_embed(
                "Cooldown Active",
                f"Please wait **{error.retry_after:.1f}s** before using this command again.",
            )
        elif isinstance(error, app_commands.CheckFailure):
            embed = error_embed("Permission Check Failed", str(error))
        else:
            self.logger.exception("Unhandled app command error: %s", error)
            embed = error_embed(
                "Unexpected Error",
                "An internal error occurred while executing this command.",
            )

        try:
            if interaction.response.is_done():
                await interaction.followup.send(embed=embed, ephemeral=True)
            else:
                await interaction.response.send_message(embed=embed, ephemeral=True)
        except discord.HTTPException as exc:
            self.logger.warning("Failed to send error response for interaction: %s", exc)

    async def close(self) -> None:
        await super().close()
        await self.db.close()


async def main() -> None:
    config = BotConfig.from_env(require_token=True)
    logger = setup_logging(config)
    bot = ModerationBot(config)
    try:
        async with bot:
            await bot.start(config.discord_token)
    except KeyboardInterrupt:
        logger.info("Shutdown requested via keyboard interrupt.")
    except discord.LoginFailure:
        logger.error("Invalid DISCORD_TOKEN. Please verify your token in .env.")
        raise


if __name__ == "__main__":
    asyncio.run(main())
