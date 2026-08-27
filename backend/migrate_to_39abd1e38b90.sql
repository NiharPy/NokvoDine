BEGIN;

-- Running upgrade f6b788904242 -> 39abd1e38b90

ALTER TABLE users ADD COLUMN facebook_user_id VARCHAR(64);

ALTER TABLE users ALTER COLUMN password_hash DROP NOT NULL;

CREATE UNIQUE INDEX ix_users_facebook_user_id ON users (facebook_user_id);

UPDATE alembic_version SET version_num='39abd1e38b90' WHERE alembic_version.version_num = 'f6b788904242';

COMMIT;

