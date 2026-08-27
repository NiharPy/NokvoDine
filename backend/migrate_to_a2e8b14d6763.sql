BEGIN;

-- Running upgrade 6e8ee5b3c174 -> a2e8b14d6763

CREATE TABLE menu_imports (
    id SERIAL NOT NULL, 
    restaurant_id INTEGER NOT NULL, 
    status VARCHAR(20) DEFAULT 'uploaded' NOT NULL, 
    filename VARCHAR(255) NOT NULL, 
    page_count INTEGER DEFAULT '0' NOT NULL, 
    last_error VARCHAR(500), 
    created_by_user_id INTEGER, 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    published_at TIMESTAMP WITH TIME ZONE, 
    PRIMARY KEY (id), 
    FOREIGN KEY(restaurant_id) REFERENCES restaurants (id) ON DELETE CASCADE, 
    FOREIGN KEY(created_by_user_id) REFERENCES users (id) ON DELETE SET NULL
);

CREATE INDEX ix_menu_imports_restaurant_id ON menu_imports (restaurant_id);

CREATE INDEX ix_menu_imports_status ON menu_imports (status);

CREATE INDEX ix_menu_imports_created_at ON menu_imports (created_at);

CREATE TABLE menu_import_items (
    id SERIAL NOT NULL, 
    import_id INTEGER NOT NULL, 
    restaurant_id INTEGER NOT NULL, 
    category_title VARCHAR(80) DEFAULT 'Menu' NOT NULL, 
    name VARCHAR(120) NOT NULL, 
    description TEXT, 
    price_paise BIGINT, 
    veg BOOLEAN DEFAULT true NOT NULL, 
    spice VARCHAR(16), 
    page INTEGER DEFAULT '1' NOT NULL, 
    source_text TEXT, 
    decision VARCHAR(16) DEFAULT 'pending' NOT NULL, 
    sort_order INTEGER DEFAULT '0' NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(import_id) REFERENCES menu_imports (id) ON DELETE CASCADE, 
    FOREIGN KEY(restaurant_id) REFERENCES restaurants (id) ON DELETE CASCADE
);

CREATE INDEX ix_menu_import_items_import_id ON menu_import_items (import_id);

CREATE INDEX ix_menu_import_items_restaurant_id ON menu_import_items (restaurant_id);

UPDATE alembic_version SET version_num='a2e8b14d6763' WHERE alembic_version.version_num = '6e8ee5b3c174';

COMMIT;

