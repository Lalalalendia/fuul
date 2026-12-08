from __future__ import annotations

INITIAL_SCHEMA_SQL = "\n                PRAGMA journal_mode = WAL;\n                PRAGMA synchronous = NORMAL;\n                PRAGMA foreign_keys = ON;\n\n                CREATE TABLE IF NOT EXISTS app_data_migrations (\n                    migration_key TEXT PRIMARY KEY,\n                    applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP\n                );\n\n                CREATE TABLE IF NOT EXISTS rulate_accounts (\n                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n                    login TEXT NOT NULL UNIQUE,\n                    site_user_id INTEGER NOT NULL UNIQUE,\n                    account_url TEXT NOT NULL DEFAULT '',\n                    user_agent TEXT NOT NULL DEFAULT '',\n                    auth_status TEXT NOT NULL DEFAULT 'new',\n                    last_auth TEXT NOT NULL DEFAULT '',\n                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP\n                );\n\n                CREATE TABLE IF NOT EXISTS projects (\n                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n                    rulate_book_id INTEGER NOT NULL UNIQUE,\n                    rulate_url TEXT NOT NULL UNIQUE,\n                    title_ru TEXT NOT NULL,\n                    rulate_chapter_count INTEGER NOT NULL DEFAULT 0,\n                    stage TEXT NOT NULL DEFAULT 'project',\n                    status TEXT NOT NULL DEFAULT 'ready',\n                    lifecycle_status TEXT NOT NULL DEFAULT 'active',\n                    is_pinned INTEGER NOT NULL DEFAULT 0,\n                    rulate_site_status TEXT NOT NULL DEFAULT '',\n                    last_error TEXT NOT NULL DEFAULT '',\n                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP\n                );\n\n                CREATE TABLE IF NOT EXISTS project_runtime_summary (\n                    project_id INTEGER PRIMARY KEY,\n                    delayed_until TEXT NOT NULL DEFAULT '',\n                    delayed_chapter_count INTEGER NOT NULL DEFAULT 0,\n                    summary_version INTEGER NOT NULL DEFAULT 1,\n                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE\n                );\n\n                CREATE TABLE IF NOT EXISTS project_sources (\n                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n                    project_id INTEGER NOT NULL,\n                    source_book_id INTEGER NOT NULL,\n                    source_url TEXT NOT NULL,\n                    domain TEXT NOT NULL,\n                    external_book_id TEXT NOT NULL,\n                    toc_count INTEGER NOT NULL DEFAULT 0,\n                    chrome_exe TEXT NOT NULL DEFAULT '',\n                    profile_dir TEXT NOT NULL DEFAULT '',\n                    is_primary INTEGER NOT NULL DEFAULT 1,\n                    auto_check INTEGER NOT NULL DEFAULT 1,\n                    last_checked_at TEXT NOT NULL DEFAULT '',\n                    last_success_at TEXT NOT NULL DEFAULT '',\n                    next_check_at TEXT NOT NULL DEFAULT '',\n                    last_toc_hash TEXT NOT NULL DEFAULT '',\n                    consecutive_errors INTEGER NOT NULL DEFAULT 0,\n                    last_check_error TEXT NOT NULL DEFAULT '',\n                    last_new_chapters INTEGER NOT NULL DEFAULT 0,\n                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    UNIQUE(project_id, source_url),\n                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE\n                );\n\n                CREATE INDEX IF NOT EXISTS idx_project_sources_project\n                ON project_sources(project_id, is_primary DESC, id ASC);\n\n                CREATE TABLE IF NOT EXISTS source_chapters (\n                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n                    project_source_id INTEGER NOT NULL,\n                    chapter_index INTEGER NOT NULL,\n                    chapter_title TEXT NOT NULL DEFAULT '',\n                    chapter_url TEXT NOT NULL DEFAULT '',\n                    source_text TEXT NOT NULL DEFAULT '',\n                    text_len INTEGER NOT NULL DEFAULT 0,\n                    parse_status TEXT NOT NULL DEFAULT 'saved',\n                    parse_error TEXT NOT NULL DEFAULT '',\n                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    UNIQUE(project_source_id, chapter_index),\n                    FOREIGN KEY(project_source_id) REFERENCES project_sources(id) ON DELETE CASCADE\n                );\n\n                CREATE INDEX IF NOT EXISTS idx_source_chapters_source\n                ON source_chapters(project_source_id, chapter_index);\n\n                CREATE TABLE IF NOT EXISTS rulate_chapters (\n                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n                    project_id INTEGER NOT NULL,\n                    toc_order INTEGER NOT NULL DEFAULT 0,\n                    rulate_chapter_id INTEGER NOT NULL,\n                    chapter_number INTEGER,\n                    chapter_title TEXT NOT NULL DEFAULT '',\n                    chapter_url TEXT NOT NULL DEFAULT '',\n                    is_paid INTEGER NOT NULL DEFAULT 0,\n                    is_delayed INTEGER NOT NULL DEFAULT 0,\n                    scheduled_at TEXT NOT NULL DEFAULT '',\n                    scheduled_text TEXT NOT NULL DEFAULT '',\n                    chapter_status TEXT NOT NULL DEFAULT '3',\n                    chapter_html TEXT NOT NULL DEFAULT '',\n                    text_len INTEGER NOT NULL DEFAULT 0,\n                    sync_status TEXT NOT NULL DEFAULT 'toc',\n                    last_error TEXT NOT NULL DEFAULT '',\n                    fetched_at TEXT NOT NULL DEFAULT '',\n                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    UNIQUE(project_id, rulate_chapter_id),\n                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE\n                );\n\n                CREATE INDEX IF NOT EXISTS idx_rulate_chapters_project\n                ON rulate_chapters(project_id, toc_order, rulate_chapter_id);\n\n                CREATE TABLE IF NOT EXISTS source_rulate_links (\n                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n                    project_id INTEGER NOT NULL,\n                    project_source_id INTEGER NOT NULL,\n                    source_chapter_index INTEGER NOT NULL,\n                    rulate_chapter_id INTEGER NOT NULL,\n                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    UNIQUE(project_source_id, source_chapter_index, rulate_chapter_id),\n                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,\n                    FOREIGN KEY(project_source_id) REFERENCES project_sources(id) ON DELETE CASCADE\n                );\n\n                CREATE INDEX IF NOT EXISTS idx_source_rulate_links_project\n                ON source_rulate_links(project_id, project_source_id, source_chapter_index, rulate_chapter_id);\n\n                CREATE TABLE IF NOT EXISTS project_glossary (\n                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n                    project_id INTEGER NOT NULL,\n                    original TEXT NOT NULL,\n                    rus TEXT NOT NULL DEFAULT '',\n                    note TEXT NOT NULL DEFAULT '',\n                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    UNIQUE(project_id, original),\n                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE\n                );\n\n                CREATE INDEX IF NOT EXISTS idx_project_glossary_project\n                ON project_glossary(project_id, original);\n\n                CREATE TABLE IF NOT EXISTS project_glossary_chapters (\n                    project_id INTEGER NOT NULL,\n                    project_source_id INTEGER NOT NULL,\n                    source_chapter_index INTEGER NOT NULL,\n                    processed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    PRIMARY KEY(project_id, project_source_id, source_chapter_index),\n                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,\n                    FOREIGN KEY(project_source_id) REFERENCES project_sources(id) ON DELETE CASCADE\n                );\n\n                CREATE INDEX IF NOT EXISTS idx_project_glossary_chapters_source\n                ON project_glossary_chapters(project_source_id, source_chapter_index);\n\n                CREATE TABLE IF NOT EXISTS automation_project_state (\n                    project_id INTEGER PRIMARY KEY,\n                    last_auto_chapter_index INTEGER NOT NULL DEFAULT 0,\n                    last_auto_rulate_id INTEGER NOT NULL DEFAULT 0,\n                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE\n                );\n\n                CREATE TABLE IF NOT EXISTS automation_runs (\n                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n                    status TEXT NOT NULL DEFAULT 'running',\n                    current_project_id INTEGER NOT NULL DEFAULT 0,\n                    current_stage TEXT NOT NULL DEFAULT 'created',\n                    current_chapter INTEGER NOT NULL DEFAULT 0,\n                    plan_json TEXT NOT NULL DEFAULT '[]',\n                    last_error TEXT NOT NULL DEFAULT '',\n                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP\n                );\n\n                CREATE INDEX IF NOT EXISTS idx_automation_runs_status\n                ON automation_runs(status, id);\n\n                CREATE TABLE IF NOT EXISTS automation_run_events (\n                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n                    run_id INTEGER NOT NULL,\n                    project_id INTEGER NOT NULL DEFAULT 0,\n                    stage TEXT NOT NULL DEFAULT '',\n                    chapter_index INTEGER NOT NULL DEFAULT 0,\n                    level TEXT NOT NULL DEFAULT 'info',\n                    message TEXT NOT NULL DEFAULT '',\n                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    FOREIGN KEY(run_id) REFERENCES automation_runs(id) ON DELETE CASCADE\n                );\n\n                CREATE INDEX IF NOT EXISTS idx_automation_run_events_run\n                ON automation_run_events(run_id, id);\n\n                CREATE INDEX IF NOT EXISTS idx_automation_run_events_project\n                ON automation_run_events(project_id, id);\n\n                CREATE TABLE IF NOT EXISTS project_api_usage (\n                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n                    project_id INTEGER NOT NULL,\n                    project_source_id INTEGER NOT NULL DEFAULT 0,\n                    session_id TEXT NOT NULL,\n                    operation TEXT NOT NULL DEFAULT 'translation',\n                    provider TEXT NOT NULL DEFAULT 'gemini',\n                    model TEXT NOT NULL DEFAULT '',\n                    status TEXT NOT NULL DEFAULT '',\n                    chapter_count INTEGER NOT NULL DEFAULT 0,\n                    provider_requests INTEGER NOT NULL DEFAULT 0,\n                    request_attempts INTEGER NOT NULL DEFAULT 0,\n                    input_tokens INTEGER NOT NULL DEFAULT 0,\n                    output_tokens INTEGER NOT NULL DEFAULT 0,\n                    thought_tokens INTEGER NOT NULL DEFAULT 0,\n                    total_tokens INTEGER NOT NULL DEFAULT 0,\n                    key_count INTEGER NOT NULL DEFAULT 0,\n                    requests_by_key_json TEXT NOT NULL DEFAULT '{}',\n                    requests_by_type_json TEXT NOT NULL DEFAULT '{}',\n                    tokens_by_key_json TEXT NOT NULL DEFAULT '{}',\n                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    UNIQUE(session_id, operation),\n                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE\n                );\n\n                CREATE INDEX IF NOT EXISTS idx_project_api_usage_project\n                ON project_api_usage(project_id, id);\n\n                CREATE TABLE IF NOT EXISTS rulate_daily_stats (\n                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n                    project_id INTEGER NOT NULL,\n                    stat_date TEXT NOT NULL,\n                    views INTEGER NOT NULL DEFAULT 0,\n                    likes INTEGER NOT NULL DEFAULT 0,\n                    thanks INTEGER NOT NULL DEFAULT 0,\n                    bookmarks INTEGER NOT NULL DEFAULT 0,\n                    income REAL NOT NULL DEFAULT 0,\n                    author_support REAL NOT NULL DEFAULT 0,\n                    purchases INTEGER NOT NULL DEFAULT 0,\n                    subscriptions INTEGER NOT NULL DEFAULT 0,\n                    audio INTEGER NOT NULL DEFAULT 0,\n                    synced_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    UNIQUE(project_id, stat_date),\n                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE\n                );\n\n                CREATE INDEX IF NOT EXISTS idx_rulate_daily_stats_project_date\n                ON rulate_daily_stats(project_id, stat_date);\n\n                CREATE INDEX IF NOT EXISTS idx_rulate_daily_stats_date_project\n                ON rulate_daily_stats(stat_date, project_id);\n\n                CREATE TABLE IF NOT EXISTS rulate_stats_sync_state (\n                    project_id INTEGER PRIMARY KEY,\n                    full_history_synced INTEGER NOT NULL DEFAULT 0,\n                    last_synced_at TEXT NOT NULL DEFAULT '',\n                    last_error TEXT NOT NULL DEFAULT '',\n                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE\n                );\n\n                CREATE TABLE IF NOT EXISTS rulate_ad_campaigns (\n                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n                    project_id INTEGER NOT NULL,\n                    account_id INTEGER NOT NULL,\n                    rulate_book_id INTEGER NOT NULL DEFAULT 0,\n                    ad_type TEXT NOT NULL DEFAULT 'site_recommend',\n                    remote_advert_id INTEGER NOT NULL DEFAULT 0,\n                    ad_label TEXT NOT NULL DEFAULT '',\n                    record_source TEXT NOT NULL DEFAULT 'local',\n                    start_date TEXT NOT NULL,\n                    end_date TEXT NOT NULL,\n                    days_count INTEGER NOT NULL DEFAULT 1,\n                    price_per_day REAL NOT NULL DEFAULT 0,\n                    total_price REAL NOT NULL DEFAULT 0,\n                    status TEXT NOT NULL DEFAULT 'active',\n                    details TEXT NOT NULL DEFAULT '',\n                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,\n                    FOREIGN KEY(account_id) REFERENCES rulate_accounts(id) ON DELETE CASCADE\n                );\n\n                CREATE INDEX IF NOT EXISTS idx_rulate_ad_campaigns_project_dates\n                ON rulate_ad_campaigns(project_id, start_date, end_date);\n\n                CREATE INDEX IF NOT EXISTS idx_rulate_ad_campaigns_account\n                ON rulate_ad_campaigns(account_id, id);\n\n                CREATE TABLE IF NOT EXISTS chapter_ads (\n                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n                    owner_project_id INTEGER NOT NULL,\n                    rulate_chapter_id INTEGER NOT NULL,\n                    chapter_url TEXT NOT NULL DEFAULT '',\n                    ad_html TEXT NOT NULL DEFAULT '',\n                    needs_regen INTEGER NOT NULL DEFAULT 0,\n                    last_action TEXT NOT NULL DEFAULT '',\n                    last_error TEXT NOT NULL DEFAULT '',\n                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    UNIQUE(owner_project_id, rulate_chapter_id),\n                    FOREIGN KEY(owner_project_id) REFERENCES projects(id) ON DELETE CASCADE\n                );\n\n                CREATE INDEX IF NOT EXISTS idx_chapter_ads_owner_regen\n                ON chapter_ads(owner_project_id, needs_regen, rulate_chapter_id);\n\n                CREATE TABLE IF NOT EXISTS chapter_ad_projects (\n                    chapter_ad_id INTEGER NOT NULL,\n                    advertised_project_id INTEGER NOT NULL,\n                    position INTEGER NOT NULL DEFAULT 0,\n                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    PRIMARY KEY(chapter_ad_id, advertised_project_id),\n                    FOREIGN KEY(chapter_ad_id) REFERENCES chapter_ads(id) ON DELETE CASCADE,\n                    FOREIGN KEY(advertised_project_id) REFERENCES projects(id) ON DELETE CASCADE\n                );\n\n                CREATE INDEX IF NOT EXISTS idx_chapter_ad_projects_advertised\n                ON chapter_ad_projects(advertised_project_id, chapter_ad_id);\n\n                CREATE TRIGGER IF NOT EXISTS trg_projects_mark_ad_regen_before_delete\n                BEFORE DELETE ON projects\n                BEGIN\n                    UPDATE chapter_ads\n                    SET needs_regen = 1, updated_at = CURRENT_TIMESTAMP\n                    WHERE id IN (\n                        SELECT chapter_ad_id\n                        FROM chapter_ad_projects\n                        WHERE advertised_project_id = OLD.id\n                    );\n                END;\n\n                CREATE TABLE IF NOT EXISTS rulate_source_discovery (\n                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n                    account_id INTEGER NOT NULL,\n                    project_id INTEGER,\n                    rulate_book_id INTEGER NOT NULL,\n                    source_url TEXT NOT NULL DEFAULT '',\n                    source_domain TEXT NOT NULL DEFAULT '',\n                    alt_titles_json TEXT NOT NULL DEFAULT '[]',\n                    scan_status TEXT NOT NULL DEFAULT '',\n                    last_error TEXT NOT NULL DEFAULT '',\n                    scanned_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    UNIQUE(account_id, rulate_book_id),\n                    FOREIGN KEY(account_id) REFERENCES rulate_accounts(id) ON DELETE CASCADE,\n                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE SET NULL\n                );\n\n                CREATE INDEX IF NOT EXISTS idx_rulate_source_discovery_account_book\n                ON rulate_source_discovery(account_id, rulate_book_id DESC);\n\n                CREATE INDEX IF NOT EXISTS idx_rulate_source_discovery_domain\n                ON rulate_source_discovery(source_domain, rulate_book_id DESC);\n\n                CREATE INDEX IF NOT EXISTS idx_rulate_source_discovery_project\n                ON rulate_source_discovery(project_id);\n\n                CREATE TABLE IF NOT EXISTS account_full_sync_runs (\n                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n                    account_id INTEGER NOT NULL,\n                    status TEXT NOT NULL DEFAULT 'running',\n                    options_json TEXT NOT NULL DEFAULT '{}',\n                    current_stage TEXT NOT NULL DEFAULT '',\n                    stage_index INTEGER NOT NULL DEFAULT 0,\n                    last_error TEXT NOT NULL DEFAULT '',\n                    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    finished_at TEXT NOT NULL DEFAULT '',\n                    FOREIGN KEY(account_id) REFERENCES rulate_accounts(id) ON DELETE CASCADE\n                );\n\n                CREATE INDEX IF NOT EXISTS idx_account_full_sync_runs_status\n                ON account_full_sync_runs(status, updated_at DESC);\n\n                CREATE TABLE IF NOT EXISTS account_full_sync_events (\n                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n                    run_id INTEGER NOT NULL,\n                    stage TEXT NOT NULL DEFAULT '',\n                    level TEXT NOT NULL DEFAULT 'info',\n                    message TEXT NOT NULL DEFAULT '',\n                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n                    FOREIGN KEY(run_id) REFERENCES account_full_sync_runs(id) ON DELETE CASCADE\n                );\n\n                CREATE INDEX IF NOT EXISTS idx_account_full_sync_events_run\n                ON account_full_sync_events(run_id, id);\n                "

TRANSLATOR_SCHEMA_SQL = """
                CREATE TABLE IF NOT EXISTS rulate_translator_profiles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    site_user_id INTEGER,
                    login TEXT NOT NULL DEFAULT '',
                    display_name TEXT NOT NULL DEFAULT '',
                    profile_url TEXT NOT NULL DEFAULT '',
                    first_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE UNIQUE INDEX IF NOT EXISTS idx_rulate_translator_profiles_site_user
                ON rulate_translator_profiles(site_user_id)
                WHERE site_user_id IS NOT NULL AND site_user_id > 0;

                CREATE INDEX IF NOT EXISTS idx_rulate_translator_profiles_login
                ON rulate_translator_profiles(login COLLATE NOCASE);

                CREATE TABLE IF NOT EXISTS rulate_book_team_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id INTEGER NOT NULL,
                    observed_date TEXT NOT NULL,
                    observed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    fingerprint TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'rulate_members',
                    member_count INTEGER NOT NULL DEFAULT 0,
                    known_share_total REAL NOT NULL DEFAULT 0,
                    unknown_share_count INTEGER NOT NULL DEFAULT 0,
                    share_status TEXT NOT NULL DEFAULT 'unknown',
                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_rulate_book_team_snapshots_project
                ON rulate_book_team_snapshots(project_id, observed_date, id);

                CREATE TABLE IF NOT EXISTS rulate_book_team_members (
                    snapshot_id INTEGER NOT NULL,
                    translator_id INTEGER NOT NULL,
                    share_percent REAL,
                    share_source TEXT NOT NULL DEFAULT 'unknown',
                    is_creator INTEGER NOT NULL DEFAULT 0,
                    role TEXT NOT NULL DEFAULT '',
                    raw_label TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY(snapshot_id, translator_id),
                    FOREIGN KEY(snapshot_id) REFERENCES rulate_book_team_snapshots(id) ON DELETE CASCADE,
                    FOREIGN KEY(translator_id) REFERENCES rulate_translator_profiles(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_rulate_book_team_members_translator
                ON rulate_book_team_members(translator_id, snapshot_id);

                CREATE TABLE IF NOT EXISTS rulate_book_team_sync_state (
                    project_id INTEGER PRIMARY KEY,
                    last_synced_at TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
                );
"""


BOOSTY_SCHEMA_SQL = r"""
                CREATE TABLE IF NOT EXISTS boosty_accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    creator_slug TEXT NOT NULL UNIQUE,
                    profile_dir TEXT NOT NULL DEFAULT '',
                    auth_status TEXT NOT NULL DEFAULT 'new',
                    last_level_sync_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS boosty_subscription_levels (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    price_text TEXT NOT NULL DEFAULT '',
                    remote_key TEXT NOT NULL DEFAULT '',
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    active INTEGER NOT NULL DEFAULT 1,
                    discovered_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(account_id, name),
                    FOREIGN KEY(account_id) REFERENCES boosty_accounts(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_boosty_subscription_levels_account
                ON boosty_subscription_levels(account_id, active DESC, sort_order ASC, id ASC);

                CREATE TABLE IF NOT EXISTS boosty_project_settings (
                    project_id INTEGER PRIMARY KEY,
                    account_id INTEGER NOT NULL,
                    start_chapter_index INTEGER NOT NULL DEFAULT 1,
                    first_part_number INTEGER NOT NULL DEFAULT 1,
                    char_limit INTEGER NOT NULL DEFAULT 90000,
                    access_mode TEXT NOT NULL DEFAULT 'subscribers',
                    subscription_level_id INTEGER,
                    first_publish_at TEXT NOT NULL DEFAULT '',
                    interval_days INTEGER NOT NULL DEFAULT 1,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
                    FOREIGN KEY(account_id) REFERENCES boosty_accounts(id) ON DELETE CASCADE,
                    FOREIGN KEY(subscription_level_id) REFERENCES boosty_subscription_levels(id) ON DELETE SET NULL
                );

                CREATE INDEX IF NOT EXISTS idx_boosty_project_settings_account
                ON boosty_project_settings(account_id, enabled DESC, project_id ASC);

                CREATE TABLE IF NOT EXISTS boosty_posts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id INTEGER NOT NULL,
                    account_id INTEGER NOT NULL,
                    project_source_id INTEGER NOT NULL,
                    part_number INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    first_chapter_index INTEGER NOT NULL,
                    last_chapter_index INTEGER NOT NULL,
                    body_text TEXT NOT NULL,
                    char_count INTEGER NOT NULL,
                    scheduled_at TEXT NOT NULL DEFAULT '',
                    access_mode TEXT NOT NULL DEFAULT 'subscribers',
                    subscription_level_id INTEGER,
                    status TEXT NOT NULL DEFAULT 'ready',
                    remote_url TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    published_at TEXT NOT NULL DEFAULT '',
                    UNIQUE(project_id, part_number),
                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
                    FOREIGN KEY(account_id) REFERENCES boosty_accounts(id) ON DELETE CASCADE,
                    FOREIGN KEY(project_source_id) REFERENCES project_sources(id) ON DELETE CASCADE,
                    FOREIGN KEY(subscription_level_id) REFERENCES boosty_subscription_levels(id) ON DELETE SET NULL
                );

                CREATE INDEX IF NOT EXISTS idx_boosty_posts_status_schedule
                ON boosty_posts(status, scheduled_at, id);

                CREATE INDEX IF NOT EXISTS idx_boosty_posts_project_part
                ON boosty_posts(project_id, part_number);

                CREATE TABLE IF NOT EXISTS boosty_external_posts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id INTEGER NOT NULL,
                    creator_slug TEXT NOT NULL,
                    title TEXT NOT NULL,
                    part_number INTEGER NOT NULL,
                    first_chapter_index INTEGER NOT NULL,
                    last_chapter_index INTEGER NOT NULL,
                    remote_url TEXT NOT NULL UNIQUE,
                    confirmation_status TEXT NOT NULL DEFAULT 'linked',
                    publication_state TEXT NOT NULL DEFAULT 'published',
                    scheduled_at TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    confirmed_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_boosty_external_posts_project
                ON boosty_external_posts(project_id, part_number);

                CREATE TABLE IF NOT EXISTS boosty_publish_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    boosty_post_id INTEGER NOT NULL,
                    event TEXT NOT NULL,
                    details TEXT NOT NULL DEFAULT '',
                    remote_url TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(boosty_post_id) REFERENCES boosty_posts(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_boosty_publish_events_post
                ON boosty_publish_events(boosty_post_id, id);

                CREATE TABLE IF NOT EXISTS boosty_post_chapters (
                    boosty_post_id INTEGER NOT NULL,
                    project_source_id INTEGER NOT NULL,
                    chapter_index INTEGER NOT NULL,
                    position INTEGER NOT NULL,
                    block_char_count INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(boosty_post_id, chapter_index),
                    UNIQUE(project_source_id, chapter_index),
                    FOREIGN KEY(boosty_post_id) REFERENCES boosty_posts(id) ON DELETE CASCADE,
                    FOREIGN KEY(project_source_id) REFERENCES project_sources(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_boosty_post_chapters_source
                ON boosty_post_chapters(project_source_id, chapter_index);
"""

COMPATIBILITY_OPERATIONS = (
    ('column', 'boosty_posts', 'confirmation_method', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'boosty_posts', 'confirmed_at', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'projects', 'account_id', 'INTEGER NOT NULL DEFAULT 0'),
    ('sql', 'CREATE INDEX IF NOT EXISTS idx_projects_account ON projects(account_id, id)'),
    ('column', 'projects', 'cover_url', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'projects', 'rulate_genres_json', "TEXT NOT NULL DEFAULT '[]'"),
    ('column', 'projects', 'rulate_tags_json', "TEXT NOT NULL DEFAULT '[]'"),
    ('column', 'projects', 'rulate_metadata_checked_at', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'projects', 'rulate_genres_seen', 'INTEGER NOT NULL DEFAULT 0'),
    ('column', 'projects', 'rulate_tags_seen', 'INTEGER NOT NULL DEFAULT 0'),
    ('sql', """
        CREATE TABLE IF NOT EXISTS rulate_book_cover_files (
            project_id INTEGER PRIMARY KEY,
            source_url TEXT NOT NULL,
            extension TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            content BLOB NOT NULL,
            downloaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
    """),
    ('sql', """
        CREATE TABLE IF NOT EXISTS rulate_rescued_chapters (
            project_id INTEGER NOT NULL,
            rulate_chapter_id INTEGER NOT NULL,
            toc_order INTEGER NOT NULL DEFAULT 0,
            chapter_number INTEGER,
            chapter_title TEXT NOT NULL DEFAULT '',
            chapter_url TEXT NOT NULL DEFAULT '',
            is_paid INTEGER NOT NULL DEFAULT 0,
            is_delayed INTEGER NOT NULL DEFAULT 0,
            chapter_html TEXT NOT NULL DEFAULT '',
            text_len INTEGER NOT NULL DEFAULT 0,
            sync_status TEXT NOT NULL DEFAULT 'toc',
            fetched_at TEXT NOT NULL DEFAULT '',
            rescued_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(project_id, rulate_chapter_id),
            FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
    """),
    ('column', 'projects', 'lifecycle_status', "TEXT NOT NULL DEFAULT 'active'"),
    ('column', 'projects', 'is_pinned', 'INTEGER NOT NULL DEFAULT 0'),
    ('column', 'projects', 'rulate_site_status', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'projects', 'rulate_registered_at', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'projects', 'rulate_bookmark_count', 'INTEGER DEFAULT NULL'),
    ('column', 'project_runtime_summary', 'rulate_local_total_count', 'INTEGER NOT NULL DEFAULT 0'),
    ('column', 'project_runtime_summary', 'rulate_synced_chapter_count', 'INTEGER NOT NULL DEFAULT 0'),
    ('column', 'projects', 'rulate_bookmark_checked_at', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'projects', 'ads_excluded', 'INTEGER NOT NULL DEFAULT 0'),
    ('column', 'projects', 'ad_title', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'projects', 'ads_is_new', 'INTEGER NOT NULL DEFAULT 0'),
    ('column', 'projects', 'ads_new_excluded', 'INTEGER NOT NULL DEFAULT 0'),
    ('column', 'rulate_accounts', 'ads_pool_mode', "TEXT NOT NULL DEFAULT 'all'"),
    ('column', 'rulate_accounts', 'ads_new_min_book_id', 'INTEGER NOT NULL DEFAULT 0'),
    ('column', 'rulate_accounts', 'ads_settings_revision', 'INTEGER NOT NULL DEFAULT 0'),
    ('column', 'projects', 'translation_prompt_name', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'projects', 'translation_prompt_text', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'rulate_ad_campaigns', 'remote_advert_id', 'INTEGER NOT NULL DEFAULT 0'),
    ('column', 'rulate_ad_campaigns', 'ad_label', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'rulate_ad_campaigns', 'record_source', "TEXT NOT NULL DEFAULT 'local'"),
    ('sql', '\n                CREATE UNIQUE INDEX IF NOT EXISTS idx_rulate_ad_campaigns_account_remote\n                ON rulate_ad_campaigns(account_id, remote_advert_id)\n                WHERE remote_advert_id > 0\n                '),
    ('column', 'rulate_chapters', 'scheduled_at', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'rulate_chapters', 'scheduled_text', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'rulate_source_discovery', 'alt_titles_json', "TEXT NOT NULL DEFAULT '[]'"),
    ('column', 'project_sources', 'chrome_exe', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'project_sources', 'profile_dir', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'project_sources', 'auto_check', 'INTEGER NOT NULL DEFAULT 1'),
    ('column', 'project_sources', 'last_checked_at', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'project_sources', 'last_success_at', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'project_sources', 'next_check_at', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'project_sources', 'last_toc_hash', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'project_sources', 'consecutive_errors', 'INTEGER NOT NULL DEFAULT 0'),
    ('column', 'project_sources', 'last_check_error', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'project_sources', 'last_new_chapters', 'INTEGER NOT NULL DEFAULT 0'),
    ('column', 'source_chapters', 'normalized_source_text', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'source_chapters', 'normalized_text_len', 'INTEGER NOT NULL DEFAULT 0'),
    ('column', 'source_chapters', 'normalization_status', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'source_chapters', 'normalization_meta_json', "TEXT NOT NULL DEFAULT '{}'"),
    ('column', 'source_chapters', 'normalized_at', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'source_chapters', 'edited_source_text', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'source_chapters', 'edited_text_len', 'INTEGER NOT NULL DEFAULT 0'),
    ('column', 'source_chapters', 'edited_at', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'source_chapters', 'translated_html', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'source_chapters', 'translated_text', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'source_chapters', 'translated_text_len', 'INTEGER NOT NULL DEFAULT 0'),
    ('column', 'source_chapters', 'translation_status', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'source_chapters', 'translation_error', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'source_chapters', 'translation_source_hash', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'source_chapters', 'translated_at', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'source_chapters', 'translation_edited_at', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'source_chapters', 'translation_qc_json', "TEXT NOT NULL DEFAULT '{}'"),
    ('column', 'source_chapters', 'translation_quality_status', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'source_chapters', 'translation_quality_json', "TEXT NOT NULL DEFAULT '{}'"),
    ('column', 'source_chapters', 'translation_revision_id', 'INTEGER NOT NULL DEFAULT 0'),
    ('column', 'source_chapters', 'publish_status', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'source_chapters', 'publish_error', "TEXT NOT NULL DEFAULT ''"),
    ('column', 'source_chapters', 'rulate_chapter_id', 'INTEGER NOT NULL DEFAULT 0'),
    ('column', 'source_chapters', 'published_at', "TEXT NOT NULL DEFAULT ''"),
    ('sql', 'CREATE INDEX IF NOT EXISTS idx_rulate_chapters_list_cover ON rulate_chapters(project_id, sync_status, text_len)'),
    ('sql', 'CREATE INDEX IF NOT EXISTS idx_source_chapters_ready_cover ON source_chapters(project_source_id, translation_status, chapter_index, translated_text_len)'),
)

AD_POLICY_REPAIR_SQL = "\n                UPDATE chapter_ads\n                SET needs_regen = 1,\n                    last_error = CASE\n                        WHEN TRIM(last_error) = '' THEN 'ad pool policy changed: account/cover'\n                        ELSE last_error\n                    END,\n                    updated_at = CURRENT_TIMESTAMP\n                WHERE id IN (\n                    SELECT DISTINCT cap.chapter_ad_id\n                    FROM chapter_ad_projects cap\n                    JOIN chapter_ads ca ON ca.id = cap.chapter_ad_id\n                    JOIN projects owner ON owner.id = ca.owner_project_id\n                    JOIN projects advertised ON advertised.id = cap.advertised_project_id\n                    WHERE owner.account_id <> advertised.account_id\n                       OR TRIM(COALESCE(advertised.cover_url, '')) = ''\n                )\n                "

EDITED_TRANSLATION_BACKFILL_SQL = "\n                UPDATE source_chapters\n                SET translation_edited_at = CASE WHEN translated_at <> '' THEN translated_at ELSE updated_at END\n                WHERE translation_status = 'edited' AND translation_edited_at = ''\n                "

__all__ = [
    "INITIAL_SCHEMA_SQL",
    "TRANSLATOR_SCHEMA_SQL",
    "BOOSTY_SCHEMA_SQL",
    "COMPATIBILITY_OPERATIONS",
    "AD_POLICY_REPAIR_SQL",
    "EDITED_TRANSLATION_BACKFILL_SQL",
]

# Additive Book-first v2 schema, run after the legacy schema initialization.
# Existing project IDs, translations and linked accounts are never migrated.
BOOK_LINKS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS book_catalog_links (
    catalog_kind TEXT NOT NULL CHECK (catalog_kind IN ('full','standalone','external')),
    catalog_path TEXT NOT NULL DEFAULT '',
    catalog_book_id INTEGER NOT NULL CHECK (catalog_book_id > 0),
    catalog_created_at TEXT NOT NULL,
    catalog_cn_title TEXT NOT NULL DEFAULT '',
    project_id INTEGER NOT NULL UNIQUE,
    linked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(catalog_kind,catalog_path,catalog_book_id),
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
);
"""


# A catalog-specific source locator, never a foreign ID in the internal parser DB.
BOOK_SOURCE_LINKS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS project_source_catalog_links (
    project_source_id INTEGER PRIMARY KEY,
    catalog_kind TEXT NOT NULL CHECK (catalog_kind IN ('standalone','external')),
    catalog_path TEXT NOT NULL DEFAULT '',
    catalog_book_id INTEGER NOT NULL CHECK (catalog_book_id > 0),
    catalog_created_at TEXT NOT NULL,
    catalog_cn_title TEXT NOT NULL DEFAULT '',
    toc_anchor_count INTEGER NOT NULL CHECK (toc_anchor_count > 0),
    toc_anchor_hash TEXT NOT NULL,
    linked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(project_source_id) REFERENCES project_sources(id) ON DELETE CASCADE
);
"""


# Additive selection data: China Manager remains a read-only source catalog.
# A row exists only when the operator made an explicit choice.
BOOK_FUNNEL_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS book_funnel_choices (
    catalog_kind TEXT NOT NULL CHECK (catalog_kind IN ('full','standalone','external','project')),
    catalog_path TEXT NOT NULL DEFAULT '',
    catalog_book_id INTEGER NOT NULL CHECK (catalog_book_id > 0),
    catalog_created_at TEXT NOT NULL DEFAULT '',
    catalog_cn_title TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL CHECK (stage IN ('found','selected','active','excluded','paused')),
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(catalog_kind,catalog_path,catalog_book_id)
);
CREATE INDEX IF NOT EXISTS idx_book_funnel_choices_stage ON book_funnel_choices(stage);
"""
