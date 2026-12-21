PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS guild_configs (
    guild_id INTEGER PRIMARY KEY,
    mod_log_channel_id INTEGER,
    automod_log_channel_id INTEGER,
    warning_log_channel_id INTEGER,
    timeout_log_channel_id INTEGER,
    ban_log_channel_id INTEGER,
    raid_alert_channel_id INTEGER,
    security_alert_channel_id INTEGER,
    mute_role_id INTEGER,
    leader_role_id INTEGER,
    head_mod_role_id INTEGER,
    senior_mod_role_id INTEGER,
    moderator_role_id INTEGER,
    trial_mod_role_id INTEGER,
    dm_notifications INTEGER NOT NULL DEFAULT 1,
    allow_auto_ban INTEGER NOT NULL DEFAULT 0,
    allow_auto_kick INTEGER NOT NULL DEFAULT 0,
    log_retention_days INTEGER NOT NULL DEFAULT 90,
    log_categories_config TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS message_snapshots (
    message_id INTEGER PRIMARY KEY,
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    author_id INTEGER NOT NULL,
    author_name TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    original_content TEXT,
    attachments TEXT NOT NULL DEFAULT '[]',
    embeds_count INTEGER NOT NULL DEFAULT 0,
    reply_to_id INTEGER,
    edit_log_channel_id INTEGER,
    edit_log_message_id INTEGER,
    edit_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_snapshots_guild_channel ON message_snapshots (guild_id, channel_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS activity_logs (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    category TEXT NOT NULL,
    event_type TEXT NOT NULL,
    actor_id INTEGER,
    target_id INTEGER,
    channel_id INTEGER,
    message_id INTEGER,
    before_state TEXT,
    after_state TEXT,
    event_timestamp TEXT NOT NULL,
    audit_log_id INTEGER,
    evidence_metadata TEXT,
    dedup_key TEXT,
    delivered INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_activity_guild_cat_ts ON activity_logs (guild_id, category, event_timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_activity_guild_actor ON activity_logs (guild_id, actor_id);
CREATE INDEX IF NOT EXISTS idx_activity_guild_target ON activity_logs (guild_id, target_id);
CREATE INDEX IF NOT EXISTS idx_activity_guild_channel ON activity_logs (guild_id, channel_id);
CREATE INDEX IF NOT EXISTS idx_activity_guild_message ON activity_logs (guild_id, message_id);

CREATE TABLE IF NOT EXISTS members (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    violation_score REAL NOT NULL DEFAULT 0.0,
    total_violations INTEGER NOT NULL DEFAULT 0,
    last_violation_at TEXT,
    last_nickname TEXT,
    is_whitelisted INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS automod_whitelist (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    added_by INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(guild_id, entity_type, entity_id)
);

CREATE TABLE IF NOT EXISTS blocked_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    item_type TEXT NOT NULL,
    value TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'medium',
    added_by INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(guild_id, item_type, value)
);

CREATE TABLE IF NOT EXISTS raid_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    triggered_at TEXT NOT NULL,
    join_count INTEGER NOT NULL,
    lockdown_active INTEGER NOT NULL DEFAULT 1,
    lockdown_until TEXT,
    resolved_at TEXT,
    resolved_by INTEGER,
    details TEXT
);

CREATE INDEX IF NOT EXISTS idx_raid_events_guild ON raid_events (guild_id, lockdown_active);

CREATE TABLE IF NOT EXISTS appeals (
    appeal_id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    case_id INTEGER,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    reviewed_by INTEGER,
    review_note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_appeals_guild_status ON appeals (guild_id, status);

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
    severity TEXT,
    confidence REAL,
    evidence TEXT,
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
    sensitivity TEXT NOT NULL DEFAULT 'medium',
    anti_spam INTEGER NOT NULL DEFAULT 1,
    anti_flood INTEGER NOT NULL DEFAULT 1,
    duplicate_detection INTEGER NOT NULL DEFAULT 1,
    mention_spam INTEGER NOT NULL DEFAULT 1,
    emoji_spam INTEGER NOT NULL DEFAULT 1,
    suspicious_links INTEGER NOT NULL DEFAULT 1,
    invite_links INTEGER NOT NULL DEFAULT 1,
    bad_words INTEGER NOT NULL DEFAULT 1,
    anti_abuse INTEGER NOT NULL DEFAULT 1,
    excessive_caps INTEGER NOT NULL DEFAULT 1,
    repeated_chars INTEGER NOT NULL DEFAULT 1,
    new_account_protection INTEGER NOT NULL DEFAULT 1,
    impersonation_protection INTEGER NOT NULL DEFAULT 1,
    raid_detection INTEGER NOT NULL DEFAULT 1,
    mass_bot_join INTEGER NOT NULL DEFAULT 1,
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
    lockdown_duration_seconds INTEGER NOT NULL DEFAULT 600,
    violation_decay_hours INTEGER NOT NULL DEFAULT 24,
    confidence_threshold REAL NOT NULL DEFAULT 0.65,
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
    category TEXT NOT NULL DEFAULT 'spam',
    rule_name TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'medium',
    confidence REAL NOT NULL DEFAULT 1.0,
    score_delta REAL NOT NULL DEFAULT 1.0,
    details TEXT,
    evidence TEXT,
    incident_hash TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_automod_violations_user ON automod_violations (guild_id, user_id, created_at);

CREATE TABLE IF NOT EXISTS ticket_configs (
    guild_id INTEGER PRIMARY KEY,
    category_id INTEGER,
    staff_role_id INTEGER,
    transcript_channel_id INTEGER,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tickets (
    ticket_id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    topic TEXT NOT NULL DEFAULT 'Support',
    status TEXT NOT NULL DEFAULT 'open',
    closed_by INTEGER,
    created_at TEXT NOT NULL,
    closed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_tickets_guild_user ON tickets (guild_id, user_id, status);

CREATE TABLE IF NOT EXISTS welcome_configs (
    guild_id INTEGER PRIMARY KEY,
    welcome_enabled INTEGER NOT NULL DEFAULT 0,
    welcome_channel_id INTEGER,
    welcome_message TEXT NOT NULL DEFAULT 'Welcome to **{server}**, {user}! You are member #{count}.',
    leave_enabled INTEGER NOT NULL DEFAULT 0,
    leave_channel_id INTEGER,
    leave_message TEXT NOT NULL DEFAULT '**{user}** has left **{server}**.',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reaction_roles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    emoji TEXT NOT NULL,
    role_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(guild_id, message_id, emoji)
);

CREATE TABLE IF NOT EXISTS giveaways (
    giveaway_id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    message_id INTEGER,
    host_id INTEGER NOT NULL,
    prize TEXT NOT NULL,
    winner_count INTEGER NOT NULL DEFAULT 1,
    ends_at TEXT NOT NULL,
    ended INTEGER NOT NULL DEFAULT 0,
    winners TEXT NOT NULL DEFAULT '[]',
    entrants TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_giveaways_due ON giveaways (ended, ends_at);

CREATE TABLE IF NOT EXISTS polls (
    poll_id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    message_id INTEGER,
    author_id INTEGER NOT NULL,
    question TEXT NOT NULL,
    options TEXT NOT NULL DEFAULT '[]',
    votes TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS leveling_configs (
    guild_id INTEGER PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    announce_channel_id INTEGER,
    xp_per_message INTEGER NOT NULL DEFAULT 15,
    cooldown_seconds INTEGER NOT NULL DEFAULT 60,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_levels (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    xp INTEGER NOT NULL DEFAULT 0,
    level INTEGER NOT NULL DEFAULT 0,
    total_messages INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);

CREATE INDEX IF NOT EXISTS idx_user_levels_lb ON user_levels (guild_id, xp DESC);
