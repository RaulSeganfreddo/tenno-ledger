-- Tenno Ledger schema v0.3: non-item sources of Mastery.
-- user_source_progress and profile_import_state are personal data. Like
-- user_item_progress they have no foreign key to catalog tables, and a
-- catalog operation never writes them.

BEGIN IMMEDIATE;

CREATE TABLE mastery_sources (
    id                  TEXT PRIMARY KEY,
    kind                TEXT NOT NULL,
    name                TEXT NOT NULL,
    group_name          TEXT NOT NULL,
    max_level           INTEGER NOT NULL,
    points_per_level    INTEGER NOT NULL,
    provenance_json     TEXT NOT NULL,
    is_active           INTEGER NOT NULL CHECK (is_active IN (0, 1)),
    first_seen_snapshot TEXT NOT NULL,
    last_seen_snapshot  TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE TABLE mastery_source_external_ids (
    source_id     TEXT NOT NULL,
    source        TEXT NOT NULL,
    external_id   TEXT NOT NULL,
    external_name TEXT,
    PRIMARY KEY (source, external_id),
    FOREIGN KEY (source_id) REFERENCES mastery_sources (id) ON DELETE RESTRICT
);

CREATE TABLE user_source_progress (
    source_id       TEXT PRIMARY KEY,
    level           INTEGER NOT NULL DEFAULT 0 CHECK (level >= 0),
    steel_path      INTEGER NOT NULL DEFAULT 0 CHECK (steel_path IN (0, 1)),
    last_known_name TEXT,
    last_known_kind TEXT,
    updated_at      TEXT NOT NULL
);

-- At most one row: what the last profile import could not account for.
CREATE TABLE profile_import_state (
    id                INTEGER PRIMARY KEY CHECK (id = 1),
    imported_at       TEXT NOT NULL,
    unmatched_items   INTEGER NOT NULL,
    unmatched_sources INTEGER NOT NULL,
    unreadable        INTEGER NOT NULL
);

-- A version 2 snapshot installed before these tables existed stored its
-- items but not its sources. Forgetting that it was applied makes the next
-- start apply it again, this time completely.
DELETE FROM catalog_snapshots WHERE schema_version = 2;

INSERT INTO schema_migrations (version, applied_at)
VALUES (2, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'));

COMMIT;
