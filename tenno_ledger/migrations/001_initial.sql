-- Tenno Ledger schema v0.1.
-- See docs/data-contract.md, section "SQLite schema contract".
-- Catalog installation and refresh may never delete or rewrite rows in
-- user_item_progress; that table deliberately has no foreign key to
-- catalog_items.

BEGIN IMMEDIATE;

CREATE TABLE schema_migrations (
    version     INTEGER PRIMARY KEY,
    applied_at  TEXT NOT NULL
);

CREATE TABLE catalog_snapshots (
    sha256               TEXT PRIMARY KEY,
    schema_version       INTEGER NOT NULL,
    generated_at         TEXT NOT NULL,
    applied_at           TEXT NOT NULL,
    source_metadata_json TEXT NOT NULL
);

CREATE TABLE catalog_items (
    id                  TEXT PRIMARY KEY,
    name                TEXT NOT NULL,
    name_en             TEXT,
    description         TEXT,
    category            TEXT NOT NULL,
    subcategory         TEXT,
    variant             TEXT,
    mastery_requirement INTEGER,
    mastery_kind        TEXT NOT NULL,
    max_rank            INTEGER NOT NULL,
    points_per_rank     INTEGER NOT NULL,
    credit_gate         TEXT NOT NULL,
    rank_unlock         TEXT NOT NULL,
    is_mastery_counted  INTEGER NOT NULL CHECK (is_mastery_counted IN (0, 1)),
    is_modular          INTEGER NOT NULL CHECK (is_modular IN (0, 1)),
    wiki_page           TEXT,
    icon_id             TEXT,
    provenance_json     TEXT NOT NULL,
    is_active           INTEGER NOT NULL CHECK (is_active IN (0, 1)),
    first_seen_snapshot TEXT NOT NULL,
    last_seen_snapshot  TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE TABLE catalog_external_ids (
    item_id       TEXT NOT NULL,
    source        TEXT NOT NULL,
    external_id   TEXT NOT NULL,
    external_name TEXT,
    PRIMARY KEY (source, external_id),
    FOREIGN KEY (item_id) REFERENCES catalog_items (id) ON DELETE RESTRICT
);

-- Personal progress has no foreign key to catalog_items: restored or
-- historical progress stays valid while its catalog identity is missing
-- or unresolved.
CREATE TABLE user_item_progress (
    item_id               TEXT PRIMARY KEY,
    highest_credited_rank INTEGER NOT NULL DEFAULT 0 CHECK (highest_credited_rank >= 0),
    owned                 INTEGER NOT NULL DEFAULT 0 CHECK (owned IN (0, 1)),
    crafted               INTEGER NOT NULL DEFAULT 0 CHECK (crafted IN (0, 1)),
    gilded                INTEGER NOT NULL DEFAULT 0 CHECK (gilded IN (0, 1)),
    forma_count           INTEGER NOT NULL DEFAULT 0 CHECK (forma_count >= 0),
    priority              INTEGER,
    ignored               INTEGER NOT NULL DEFAULT 0 CHECK (ignored IN (0, 1)),
    notes                 TEXT,
    last_known_name       TEXT,
    last_known_category   TEXT,
    updated_at            TEXT NOT NULL
);

-- Indexes for the actual v0.1 access paths only.
CREATE INDEX idx_catalog_items_name ON catalog_items (name);
CREATE INDEX idx_catalog_items_category ON catalog_items (category);
CREATE INDEX idx_catalog_items_active ON catalog_items (is_active);
CREATE INDEX idx_catalog_items_counted ON catalog_items (is_mastery_counted);

INSERT INTO schema_migrations (version, applied_at)
VALUES (1, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'));

COMMIT;
