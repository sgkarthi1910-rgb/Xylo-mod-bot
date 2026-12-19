# Advanced Discord Server Moderation Bot

A modular, production-ready Discord moderation bot built with **Python 3.12+**, **discord.py 2.x**, and **aiosqlite** (SQLite).

## Features

- **Ban Management:** `/ban`, `/unban`, `/tempban`, `/softban`, `/massban`, `/banlist`, `/baninfo`
- **Kick Management:** `/kick`, `/masskick`
- **Timeout & Mute Management:** `/timeout`, `/untimeout`, `/tempmute`, `/mute`, `/unmute`
- **Warning Management:** `/warn`, `/unwarn`, `/warnings`, `/clearwarns`, `/editwarn`, `/warnhistory`
- **Message & Channel Management:** `/purge`, `/clear`, `/slowmode`, `/lock`, `/unlock`, `/hide`, `/unhide`, `/nuke`
- **Moderation Information:** `/userinfo`, `/serverinfo`, `/modlogs`, `/case`, `/reason`, `/history`, `/avatar`, `/snipe`, `/editsnipe`, `/dashboard`
- **Configurable AutoMod:** Anti-spam, anti-flood, duplicate detection, mention spam, emoji spam, suspicious links, Discord invites, bad-word filter, excessive caps, repeated characters, new-account protection, raid detection, and automated escalation.
- **Staff Role Hierarchy:** Configurable role IDs for Leader, Head Moderator, Senior Moderator, Moderator, Trial Moderator, plus Server Owner protection.
- **Persistent SQLite Storage:** Cases, warnings, temporary punishment expirations, AutoMod configs, and escalation rules.

---

## Discord Developer Portal Configuration

1. Go to the [Discord Developer Portal](https://discord.com/developers/applications) and select (or create) your application.
2. Open the **Bot** tab:
   - Copy/reset your **Bot Token** and store it in `.env` as `DISCORD_TOKEN=...` (never commit `.env`).
   - Enable **Privileged Gateway Intents**:
     - **Server Members Intent** (`members = True`) — required for join/raid detection and member lookups.
     - **Message Content Intent** (`message_content = True`) — required for AutoMod content filtering and `/snipe` / `/editsnipe`.
3. Open **OAuth2 → URL Generator**:
   - Scopes: `bot`, `applications.commands`
   - Bot Permissions:
     - `Manage Roles`
     - `Manage Channels`
     - `Kick Members`
     - `Ban Members`
     - `Moderate Members` (Timeouts)
     - `Manage Messages`
     - `Read Message History`
     - `Send Messages`
     - `Embed Links`
     - `View Audit Log`
4. Use the generated URL to invite the bot to your server, and ensure the bot's role is placed **above** the roles of members it will moderate.

---

## Local Windows Execution

```powershell
cd C:\Users\hp\discord-mod-bot
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r bot\requirements.txt
copy bot\.env.example .env
# Edit .env and set DISCORD_TOKEN
python bot\main.py
```

---

## Linux / VPS Deployment (systemd)

```bash
git clone <your-repo-url> /opt/discord-mod-bot
cd /opt/discord-mod-bot
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r bot/requirements.txt
cp bot/.env.example .env
nano .env  # Add DISCORD_TOKEN
```

Create `/etc/systemd/system/discord-mod-bot.service`:

```ini
[Unit]
Description=Advanced Discord Moderation Bot
After=network.target

[Service]
Type=simple
User=www-data
WorkingDirectory=/opt/discord-mod-bot
ExecStart=/opt/discord-mod-bot/.venv/bin/python bot/main.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Enable and start:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now discord-mod-bot
sudo journalctl -u discord-mod-bot -f
```

---

## Docker Deployment

```bash
cp bot/.env.example .env
# Edit .env and set DISCORD_TOKEN
docker compose up -d --build
docker compose logs -f
```

---

## Initial Server Setup (In Discord)

1. `/config log_channel #mod-logs` — Set the moderation log channel.
2. `/config automod_channel #automod-logs` — Set a dedicated AutoMod log channel.
3. `/config staff_role rank:leader role:@Leader` (repeat for `head_mod`, `senior_mod`, `moderator`, `trial_mod`).
4. `/config view` — Verify all role mappings, channels, and escalation rules.

---

## Automated Tests

Run the test suite from the project root:

```powershell
.\.venv\Scripts\pytest.exe -v
```

## Manual Testing Checklist by Category

- **Ban Management:** Test `/ban`, `/baninfo`, `/banlist`, `/unban`, `/tempban 1m`, `/softban`, and `/massban` (verify confirmation prompt & cancellation).
- **Kick Management:** Test `/kick` and `/masskick` (verify confirmation prompt and hierarchy block on equal/higher staff).
- **Timeout & Mute:** Test `/timeout 5m`, `/untimeout`, `/tempmute 2m`, `/mute`, `/unmute`.
- **Warnings:** Test `/warn`, `/warnings`, `/editwarn`, `/unwarn`, `/warnhistory`, `/clearwarns`.
- **Messages & Channels:** Test `/purge 5`, `/clear 5 @user`, `/slowmode 10s`, `/lock`, `/unlock`, `/hide`, `/unhide`, `/nuke`.
- **Information:** Test `/userinfo`, `/serverinfo`, `/modlogs`, `/case`, `/reason`, `/history`, `/avatar`, `/snipe`, `/editsnipe`, `/dashboard`.
- **AutoMod & Escalation:** Test `/automod status`, `/automod toggle`, `/automod badword_add`, send a Discord invite link or repeated messages from a non-staff account, and verify deletion + escalation + mod-log embed.
