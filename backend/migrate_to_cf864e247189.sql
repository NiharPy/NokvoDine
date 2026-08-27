BEGIN;

-- Running upgrade 071fb6f39c1a -> cf864e247189

ALTER TABLE login_codes ADD COLUMN message_id VARCHAR(128);

ALTER TABLE login_codes ADD COLUMN accepted_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE login_codes ADD COLUMN failed_at TIMESTAMP WITH TIME ZONE;

CREATE INDEX ix_login_codes_message_id ON login_codes (message_id);

UPDATE alembic_version SET version_num='cf864e247189' WHERE alembic_version.version_num = '071fb6f39c1a';

COMMIT;

