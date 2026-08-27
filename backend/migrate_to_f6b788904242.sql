BEGIN;

-- Running upgrade f2af74162668 -> 5ae8e42c1bfb

ALTER TABLE users ADD COLUMN role VARCHAR(20) DEFAULT 'owner' NOT NULL;

CREATE INDEX ix_users_role ON users (role);

ALTER TABLE users ALTER COLUMN role DROP DEFAULT;

UPDATE alembic_version SET version_num='5ae8e42c1bfb' WHERE alembic_version.version_num = 'f2af74162668';

-- Running upgrade 5ae8e42c1bfb -> f6b788904242

CREATE TABLE admin_audit_log (
    id SERIAL NOT NULL, 
    actor_user_id INTEGER, 
    actor_name VARCHAR(32) NOT NULL, 
    action VARCHAR(48) NOT NULL, 
    target_type VARCHAR(32) NOT NULL, 
    target_id INTEGER, 
    detail JSONB, 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(actor_user_id) REFERENCES users (id) ON DELETE SET NULL
);

CREATE INDEX ix_admin_audit_log_actor_user_id ON admin_audit_log (actor_user_id);

CREATE INDEX ix_admin_audit_target ON admin_audit_log (target_type, target_id, id);

ALTER TABLE restaurants ADD COLUMN owner_phone VARCHAR(20);

UPDATE alembic_version SET version_num='f6b788904242' WHERE alembic_version.version_num = '5ae8e42c1bfb';

COMMIT;

