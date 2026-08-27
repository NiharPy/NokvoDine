BEGIN;

-- Running upgrade a2e8b14d6763 -> 071fb6f39c1a

CREATE TABLE login_codes (
    id SERIAL NOT NULL, 
    phone VARCHAR(20) NOT NULL, 
    restaurant_id INTEGER NOT NULL, 
    code_hash VARCHAR(64) NOT NULL, 
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    attempts INTEGER DEFAULT '0' NOT NULL, 
    consumed_at TIMESTAMP WITH TIME ZONE, 
    delivered_at TIMESTAMP WITH TIME ZONE, 
    last_error VARCHAR(500), 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(restaurant_id) REFERENCES restaurants (id) ON DELETE CASCADE
);

CREATE INDEX ix_login_codes_phone ON login_codes (phone);

CREATE INDEX ix_login_codes_restaurant_id ON login_codes (restaurant_id);

CREATE INDEX ix_login_codes_expires_at ON login_codes (expires_at);

CREATE INDEX ix_login_codes_created_at ON login_codes (created_at);

UPDATE alembic_version SET version_num='071fb6f39c1a' WHERE alembic_version.version_num = 'a2e8b14d6763';

COMMIT;

