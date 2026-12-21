"""Server leveling & XP system with persistent SQLite leaderboard and configurable rewards."""

from __future__ import annotations

import time
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from utils.checks import require_staff_level
from utils.embeds import info_embed, success_embed
from utils.permissions import StaffLevel


class LevelingCog(commands.Cog, name="Leveling System"):
    """XP tracking, rank cards, leaderboards, and leveling configuration."""

    leveling_group = app_commands.Group(
        name="leveling",
        description="Configure server XP and leveling settings.",
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._xp_cooldowns: dict[tuple[int, int], float] = {}

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot:
            return
        cfg = await self.bot.db.ensure_leveling_config(message.guild.id)
        if not cfg.get("enabled", 1):
            return

        now = time.monotonic()
        key = (message.guild.id, message.author.id)
        cd = int(cfg.get("cooldown_seconds", 60))
        if now - self._xp_cooldowns.get(key, 0.0) < cd:
            return
        self._xp_cooldowns[key] = now

        xp_gain = int(cfg.get("xp_per_message", 15))
        updated, leveled_up = await self.bot.db.add_user_xp(
            message.guild.id, message.author.id, xp_gain
        )
        if leveled_up:
            ann_id = cfg.get("announce_channel_id")
            target_ch = message.guild.get_channel(int(ann_id)) if ann_id else message.channel
            if isinstance(target_ch, (discord.TextChannel, discord.Thread)):
                try:
                    await target_ch.send(
                        embed=success_embed(
                            "Level Up!",
                            f"🎉 {message.author.mention} reached **Level {updated['level']}** (`{updated['xp']} XP`)!",
                        )
                    )
                except discord.HTTPException:
                    pass

    @app_commands.command(name="rank", description="View your or another member's current level and XP.")
    @app_commands.describe(member="Member to inspect (defaults to you)")
    async def rank(
        self, interaction: discord.Interaction, member: Optional[discord.Member] = None
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        target = member or interaction.user
        row = await self.bot.db.get_user_level(interaction.guild.id, target.id)
        lvl = int(row["level"])
        xp = int(row["xp"])
        next_xp = ((lvl + 1) ** 2) * 100
        embed = info_embed(
            f"Rank — {target.display_name}",
            f"**Level:** {lvl}\n"
            f"**XP:** {xp} / {next_xp}\n"
            f"**Tracked Messages:** {row['total_messages']}",
        )
        embed.set_thumbnail(url=target.display_avatar.url)
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="leaderboard", description="View the server's top XP leaderboard.")
    async def leaderboard(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        rows = await self.bot.db.get_leaderboard(interaction.guild.id, limit=10)
        if not rows:
            await interaction.followup.send(
                embed=info_embed("Server Leaderboard", "No XP recorded yet.")
            )
            return
        lines = [
            f"**#{idx}.** <@{r['user_id']}> — Level **{r['level']}** (`{r['xp']} XP`)"
            for idx, r in enumerate(rows, start=1)
        ]
        await interaction.followup.send(
            embed=info_embed(f"🏆 {interaction.guild.name} Leaderboard", "\n".join(lines))
        )

    @leveling_group.command(name="enable", description="Enable the server leveling system.")
    @require_staff_level(StaffLevel.LEADER)
    async def enable(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        await self.bot.db.update_leveling_config(interaction.guild.id, enabled=1)
        await interaction.followup.send(
            embed=success_embed("Leveling Enabled", "XP & leveling is now **ENABLED**."), ephemeral=True
        )

    @leveling_group.command(name="disable", description="Disable the server leveling system.")
    @require_staff_level(StaffLevel.LEADER)
    async def disable(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        await self.bot.db.update_leveling_config(interaction.guild.id, enabled=0)
        await interaction.followup.send(
            embed=success_embed("Leveling Disabled", "XP & leveling is now **DISABLED**."), ephemeral=True
        )

    @leveling_group.command(name="channel", description="Set the channel for level-up announcements.")
    @app_commands.describe(channel="Target channel for level-up messages")
    @require_staff_level(StaffLevel.LEADER)
    async def channel(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        await self.bot.db.update_leveling_config(interaction.guild.id, announce_channel_id=channel.id)
        await interaction.followup.send(
            embed=success_embed("Level-Up Channel Set", f"Level-up announcements will be sent to {channel.mention}."),
            ephemeral=True,
        )

    @leveling_group.command(name="setxp", description="Set a member's XP directly.")
    @app_commands.describe(member="Target member", xp="New XP amount")
    @require_staff_level(StaffLevel.LEADER)
    async def setxp(
        self, interaction: discord.Interaction, member: discord.Member, xp: app_commands.Range[int, 0, 10000000]
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        updated = await self.bot.db.set_user_xp(interaction.guild.id, member.id, int(xp))
        await interaction.followup.send(
            embed=success_embed(
                "XP Updated",
                f"Set {member.mention}'s XP to **{updated['xp']}** (Level **{updated['level']}**).",
            ),
            ephemeral=True,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(LevelingCog(bot))
