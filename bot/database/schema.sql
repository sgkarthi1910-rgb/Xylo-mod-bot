PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS guild_configs (
    guild_id INTEGER PRIMARY KEY,
    mod_log_channel_id INTEGER,
    automod_log_channel_id INTEGER,
    mute_role_id INTEGER,
    leader_role_id INTEGER,
    head_mod_role_id INTEGER,
    senior_mod_role_id INTEGER,
    moderator_role_id INTEGER,
    trial_mod_role_id INTEGER,
    dm_notifications INTEGER NOT NULL DEFAULT 1,
    allow_auto_ban INTEGER NOT NULL DEFAULT 0,
    allow_auto_kick INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS moderation_cases (
    case_id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    guild_case_number INTEGER NOT NULL,
    moderator_id INTEGER NOT NULL,
    moderator_name TEXT NOT NULL,
    target_id INTEGER NOT NULL,
    target_name TEXT NOT NULL,
    action TEXT NOT NULL,
    reason TEXT NOT NULL,
    duration_seconds INTEGER,
    channel_id INTEGER,
    status TEXT NOT NULL DEFAULT 'active',
    log_message_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(guild_id, guild_case_number)
);

CREATE INDEX IF NOT EXISTS idx_cases_guild_target ON moderation_cases (guild_id, target_id);
CREATE INDEX IF NOT EXISTS idx_cases_guild_mod ON moderation_cases (guild_id, moderator_id);
CREATE INDEX IF NOT EXISTS idx_cases_guild_num ON moderation_cases (guild_id, guild_case_number);

CREATE TABLE IF NOT EXISTS warnings (
    warn_id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    moderator_id INTEGER NOT NULL,
    moderator_name TEXT NOT NULL,
    reason TEXT NOT NULL,
    case_id INTEGER,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_warnings_guild_user ON warnings (guild_id, user_id, active);

CREATE TABLE IF NOT EXISTS active_punishments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    punishment_type TEXT NOT NULL,
    case_id INTEGER,
    expires_at TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_active_punishments_expiry ON active_punishments (active, expires_at);
CREATE INDEX IF NOT EXISTS idx_active_punishments_user ON active_punishments (guild_id, user_id, punishment_type, active);

CREATE TABLE IF NOT EXISTS automod_configs (
    guild_id INTEGER PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    anti_spam INTEGER NOT NULL DEFAULT 1,
    anti_flood INTEGER NOT NULL DEFAULT 1,
    duplicate_detection INTEGER NOT NULL DEFAULT 1,
    mention_spam INTEGER NOT NULL DEFAULT 1,
    emoji_spam INTEGER NOT NULL DEFAULT 1,
    suspicious_links INTEGER NOT NULL DEFAULT 1,
    invite_links INTEGER NOT NULL DEFAULT 1,
    bad_words INTEGER NOT NULL DEFAULT 1,
    excessive_caps INTEGER NOT NULL DEFAULT 1,
    repeated_chars INTEGER NOT NULL DEFAULT 1,
    new_account_protection INTEGER NOT NULL DEFAULT 1,
    raid_detection INTEGER NOT NULL DEFAULT 1,
    auto_escalation INTEGER NOT NULL DEFAULT 1,
    spam_threshold INTEGER NOT NULL DEFAULT 5,
    spam_window_seconds INTEGER NOT NULL DEFAULT 5,
    flood_threshold INTEGER NOT NULL DEFAULT 8,
    flood_window_seconds INTEGER NOT NULL DEFAULT 10,
    mention_limit INTEGER NOT NULL DEFAULT 5,
    emoji_limit INTEGER NOT NULL DEFAULT 8,
    caps_percentage INTEGER NOT NULL DEFAULT 75,
    caps_min_length INTEGER NOT NULL DEFAULT 10,
    repeated_char_limit INTEGER NOT NULL DEFAULT 6,
    min_account_age_hours INTEGER NOT NULL DEFAULT 24,
    raid_join_threshold INTEGER NOT NULL DEFAULT 6,
    raid_window_seconds INTEGER NOT NULL DEFAULT 15,
    bad_words_list TEXT NOT NULL DEFAULT '[]',
    allowed_domains TEXT NOT NULL DEFAULT '[]',
    ignored_channels TEXT NOT NULL DEFAULT '[]',
    ignored_roles TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS punishment_escalation_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    violation_count INTEGER NOT NULL,
    action TEXT NOT NULL,
    duration_seconds INTEGER,
    UNIQUE(guild_id, violation_count)
);

CREATE TABLE IF NOT EXISTS automod_violations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    rule_name TEXT NOT NULL,
    severity INTEGER NOT NULL DEFAULT 1,
    details TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_automod_violations_user ON automod_violations (guild_id, user_id, created_at);
