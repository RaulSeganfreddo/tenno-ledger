-- Tenno Ledger schema v0.3: what the player marked by hand.
-- level and steel_path keep only what a profile import confirmed. A mark
-- holds what goes beyond them, so that a wrong click can never damage what
-- the game reported. Existing rows keep their values and count as confirmed.

BEGIN IMMEDIATE;

ALTER TABLE user_source_progress
    ADD COLUMN marked_level INTEGER NOT NULL DEFAULT 0
    CHECK (marked_level >= 0);

ALTER TABLE user_source_progress
    ADD COLUMN marked_steel_path INTEGER NOT NULL DEFAULT 0
    CHECK (marked_steel_path IN (0, 1));

INSERT INTO schema_migrations (version, applied_at)
VALUES (3, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'));

COMMIT;
