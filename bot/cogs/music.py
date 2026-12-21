"""Voice music playback & queue management cog."""

from __future__ import annotations

import shutil
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from utils.embeds import error_embed, info_embed, success_embed


@dataclass
class TrackItem:
    """Queued audio track metadata."""

    title: str
    source: str
    requested_by: int


class MusicCog(commands.Cog, name="Music System"):
    """Voice channel music player with per-guild queue management."""

    music_group = app_commands.Group(
        name="music",
        description="Voice channel music playback and queue controls.",
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.queues: dict[int, deque[TrackItem]] = defaultdict(deque)
        self.now_playing: dict[int, Optional[TrackItem]] = {}

    @staticmethod
    def _ffmpeg_available() -> bool:
        return shutil.which("ffmpeg") is not None

    def _play_next(self, guild: discord.Guild) -> None:
        vc = guild.voice_client
        if vc is None or not isinstance(vc, discord.VoiceClient) or not vc.is_connected():
            self.now_playing[guild.id] = None
            return
        q = self.queues[guild.id]
        if not q:
            self.now_playing[guild.id] = None
            return
        track = q.popleft()
        self.now_playing[guild.id] = track
        if self._ffmpeg_available():
            try:
                source = discord.FFmpegPCMAudio(track.source)
                vc.play(source, after=lambda _err: self._play_next(guild))
            except Exception:
                self.now_playing[guild.id] = None

    @music_group.command(name="join", description="Join your current voice channel.")
    async def join(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        if not interaction.user.voice or not interaction.user.voice.channel:
            await interaction.response.send_message(
                embed=error_embed("Not in Voice", "Join a voice channel first."), ephemeral=True
            )
            return
        await interaction.response.defer()
        ch = interaction.user.voice.channel
        try:
            if interaction.guild.voice_client:
                await interaction.guild.voice_client.move_to(ch)
            else:
                await ch.connect(timeout=15.0)
            await interaction.followup.send(
                embed=success_embed("Joined Voice", f"Connected to **{ch.name}**.")
            )
        except Exception as exc:
            await interaction.followup.send(
                embed=error_embed("Voice Connection Failed", f"Could not connect: `{exc}`"), ephemeral=True
            )

    @music_group.command(name="leave", description="Disconnect from the voice channel and clear the queue.")
    async def leave(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        vc = interaction.guild.voice_client
        self.queues[interaction.guild.id].clear()
        self.now_playing[interaction.guild.id] = None
        if vc is None:
            await interaction.response.send_message(
                embed=error_embed("Not Connected", "I am not connected to any voice channel."), ephemeral=True
            )
            return
        await interaction.response.defer()
        await vc.disconnect()
        await interaction.followup.send(
            embed=success_embed("Disconnected", "Left the voice channel and cleared the queue.")
        )

    @music_group.command(name="play", description="Queue an audio stream URL or track to play in voice.")
    @app_commands.describe(query="Direct audio URL or track title")
    async def play(self, interaction: discord.Interaction, query: str) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        if not interaction.user.voice or not interaction.user.voice.channel:
            await interaction.response.send_message(
                embed=error_embed("Not in Voice", "Join a voice channel first."), ephemeral=True
            )
            return
        await interaction.response.defer()
        vc = interaction.guild.voice_client
        if vc is None:
            try:
                vc = await interaction.user.voice.channel.connect(timeout=15.0)
            except Exception as exc:
                await interaction.followup.send(
                    embed=error_embed("Voice Unavailable", f"Could not join voice channel: `{exc}`"),
                    ephemeral=True,
                )
                return

        track = TrackItem(title=query[:100], source=query, requested_by=interaction.user.id)
        self.queues[interaction.guild.id].append(track)

        if isinstance(vc, discord.VoiceClient) and not vc.is_playing() and not vc.is_paused():
            self._play_next(interaction.guild)
            note = "" if self._ffmpeg_available() else "\n*(Note: `ffmpeg` binary not detected on host; track queued.)*"
            await interaction.followup.send(
                embed=success_embed("Now Playing", f"**{track.title}**\nRequested by {interaction.user.mention}{note}")
            )
        else:
            await interaction.followup.send(
                embed=success_embed(
                    "Added to Queue",
                    f"Queued **{track.title}** at position **#{len(self.queues[interaction.guild.id])}**.",
                )
            )

    @music_group.command(name="pause", description="Pause the current audio playback.")
    async def pause(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        vc = interaction.guild.voice_client
        if isinstance(vc, discord.VoiceClient) and vc.is_playing():
            vc.pause()
            await interaction.response.send_message(embed=info_embed("Playback Paused", "Paused current track."))
        else:
            await interaction.response.send_message(
                embed=error_embed("Nothing Playing", "No active audio playback to pause."), ephemeral=True
            )

    @music_group.command(name="resume", description="Resume paused audio playback.")
    async def resume(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        vc = interaction.guild.voice_client
        if isinstance(vc, discord.VoiceClient) and vc.is_paused():
            vc.resume()
            await interaction.response.send_message(embed=success_embed("Playback Resumed", "Resumed playback."))
        else:
            await interaction.response.send_message(
                embed=error_embed("Not Paused", "Playback is not currently paused."), ephemeral=True
            )

    @music_group.command(name="skip", description="Skip the current track.")
    async def skip(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        vc = interaction.guild.voice_client
        if isinstance(vc, discord.VoiceClient) and (vc.is_playing() or vc.is_paused()):
            vc.stop()
            await interaction.response.send_message(embed=info_embed("Track Skipped", "Skipped to the next track."))
        else:
            self._play_next(interaction.guild)
            await interaction.response.send_message(embed=info_embed("Track Skipped", "Advanced queue."))

    @music_group.command(name="stop", description="Stop playback and clear the queue.")
    async def stop(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        self.queues[interaction.guild.id].clear()
        self.now_playing[interaction.guild.id] = None
        vc = interaction.guild.voice_client
        if isinstance(vc, discord.VoiceClient) and (vc.is_playing() or vc.is_paused()):
            vc.stop()
        await interaction.response.send_message(embed=info_embed("Playback Stopped", "Stopped playback and cleared queue."))

    @music_group.command(name="queue", description="Display the current music queue.")
    async def queue(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        np = self.now_playing.get(interaction.guild.id)
        q = list(self.queues[interaction.guild.id])
        lines = []
        if np:
            lines.append(f"**Now Playing:** {np.title} (<@{np.requested_by}>)")
        for idx, item in enumerate(q[:15], start=1):
            lines.append(f"`{idx}.` {item.title} (<@{item.requested_by}>)")
        if not lines:
            lines.append("The queue is currently empty.")
        await interaction.response.send_message(embed=info_embed("🎵 Music Queue", "\n".join(lines)))

    @music_group.command(name="nowplaying", description="Show the currently playing track.")
    async def nowplaying(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        np = self.now_playing.get(interaction.guild.id)
        if not np:
            await interaction.response.send_message(
                embed=info_embed("Now Playing", "Nothing is currently playing."), ephemeral=True
            )
            return
        await interaction.response.send_message(
            embed=info_embed("🎵 Now Playing", f"**{np.title}**\nRequested by <@{np.requested_by}>")
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(MusicCog(bot))
