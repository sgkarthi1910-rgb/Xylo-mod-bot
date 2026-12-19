"""Entry point for the Advanced Discord Server Moderation Bot."""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

# Ensure bot/ directory is on sys.path when invoked from project root or bot/
BOT_DIR = Path(__file__).resolve().parent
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
        self.logging_service = LoggingService(self.db)
        self.mod_service = ModerationService(self.db, self.logging_service)
        self.punishment_service = PunishmentService(self.db, self.logging_service)
        self.automod_service = AutoModService()
        self.audit_service = AuditService(self.db)

    async def setup_hook(self) -> None:
        await self.db.connect()
        self.logger.info("Connected to SQLite database at %s", self.config.database_path)

        for cog in COGS:
            await self.load_extension(cog)
            self.logger.info("Loaded extension: %s", cog)

        self.tree.on_error = self.on_app_command_error

        if self.config.dev_guild_id:
            guild_obj = discord.Object(id=self.config.dev_guild_id)
            self.tree.copy_global_to(guild=guild_obj)
            synced = await self.tree.sync(guild=guild_obj)
            self.logger.info(
                "Synced %d slash commands to dev guild %s",
                len(synced),
                self.config.dev_guild_id,
            )
        else:
            synced = await self.tree.sync()
            self.logger.info("Synced %d global slash commands", len(synced))

    async def on_ready(self) -> None:
        if self.user:
            self.logger.info("Logged in as %s (ID: %s)", self.user, self.user.id)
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

        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)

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
