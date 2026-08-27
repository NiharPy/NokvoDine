BEGIN;

-- Running upgrade cf864e247189 -> 5882f6eca568

ALTER TABLE whatsapp_accounts ADD COLUMN platform_type VARCHAR(32);

UPDATE alembic_version SET version_num='5882f6eca568' WHERE alembic_version.version_num = 'cf864e247189';

COMMIT;

