BEGIN;

-- Running upgrade 39abd1e38b90 -> 6e8ee5b3c174

ALTER TABLE restaurants ADD COLUMN tags JSONB DEFAULT '[]' NOT NULL;

ALTER TABLE restaurants ALTER COLUMN tags DROP DEFAULT;

UPDATE alembic_version SET version_num='6e8ee5b3c174' WHERE alembic_version.version_num = '39abd1e38b90';

COMMIT;

