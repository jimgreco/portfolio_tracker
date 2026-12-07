-- Portfolio schema. Applied by migrate.py as portfolio_owner (MIGRATION_ROLE);
-- the runtime role gets DML on these tables only.

CREATE TABLE users (
    id         SERIAL      PRIMARY KEY,
    google_id  TEXT        UNIQUE,
    email      TEXT        UNIQUE NOT NULL,
    name       TEXT        NOT NULL DEFAULT '',
    picture    TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- One Plaid connection (a login at one institution).
CREATE TABLE plaid_items (
    id                   SERIAL      PRIMARY KEY,
    user_id              INTEGER     NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    item_id              TEXT        NOT NULL UNIQUE,
    access_token         TEXT        NOT NULL,          -- Fernet-encrypted
    institution_name     TEXT        NOT NULL DEFAULT '',
    status               TEXT        NOT NULL DEFAULT 'ok'
                         CHECK (status IN ('ok', 'login_required', 'error')),
    error_code           TEXT,
    last_attempt_at      TIMESTAMPTZ,
    last_synced_at       TIMESTAMPTZ,
    txns_synced_through  DATE,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_plaid_items_user ON plaid_items(user_id);

-- Linked (Plaid) and manual accounts. A disconnected Plaid account keeps its
-- history: plaid_item_id goes NULL and closed_on is set.
CREATE TABLE accounts (
    id               SERIAL      PRIMARY KEY,
    user_id          INTEGER     NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    source           TEXT        NOT NULL CHECK (source IN ('plaid', 'manual')),
    plaid_item_id    INTEGER     REFERENCES plaid_items(id) ON DELETE SET NULL,
    plaid_account_id TEXT        UNIQUE,
    name             TEXT        NOT NULL,
    official_name    TEXT,
    institution      TEXT        NOT NULL DEFAULT '',
    mask             TEXT,
    type             TEXT        NOT NULL DEFAULT 'investment',
    subtype          TEXT,
    kind             TEXT        NOT NULL DEFAULT 'asset' CHECK (kind IN ('asset', 'liability')),
    category         TEXT        NOT NULL DEFAULT 'Other',
    currency         TEXT        NOT NULL DEFAULT 'USD',
    included         BOOLEAN     NOT NULL DEFAULT TRUE,
    closed_on        DATE,
    notes            TEXT        NOT NULL DEFAULT '',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_accounts_user ON accounts(user_id);

-- Plaid securities (plaid_security_id set) and manual assets (user_id set).
CREATE TABLE securities (
    id                SERIAL        PRIMARY KEY,
    user_id           INTEGER       REFERENCES users(id) ON DELETE CASCADE,
    plaid_security_id TEXT          UNIQUE,
    ticker            TEXT,
    name              TEXT          NOT NULL,
    type              TEXT          NOT NULL DEFAULT 'other',
    asset_class       TEXT          NOT NULL DEFAULT 'Other',
    class_override    TEXT,
    close_price       NUMERIC(20,6),
    close_price_as_of DATE,
    currency          TEXT          NOT NULL DEFAULT 'USD',
    updated_at        TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
    CHECK (plaid_security_id IS NOT NULL OR user_id IS NOT NULL)
);
CREATE INDEX idx_securities_ticker ON securities(upper(ticker));

-- Current positions.
CREATE TABLE holdings (
    account_id  INTEGER       NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    security_id INTEGER       NOT NULL REFERENCES securities(id) ON DELETE CASCADE,
    quantity    NUMERIC(24,8) NOT NULL,
    price       NUMERIC(20,6),
    value       NUMERIC(16,2) NOT NULL,
    cost_basis  NUMERIC(16,2),
    price_as_of DATE,
    updated_at  TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
    PRIMARY KEY (account_id, security_id)
);
CREATE INDEX idx_holdings_security ON holdings(security_id);

-- Dated account values: one per account per day observed. History between
-- observations carries forward.
CREATE TABLE account_values (
    account_id INTEGER       NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    day        DATE          NOT NULL,
    value      NUMERIC(16,2) NOT NULL,
    source     TEXT          NOT NULL CHECK (source IN ('sync', 'manual', 'holdings')),
    PRIMARY KEY (account_id, day)
);

-- Dated position values, for asset and allocation history.
CREATE TABLE holding_values (
    account_id  INTEGER       NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    security_id INTEGER       NOT NULL REFERENCES securities(id) ON DELETE CASCADE,
    day         DATE          NOT NULL,
    quantity    NUMERIC(24,8) NOT NULL,
    value       NUMERIC(16,2) NOT NULL,
    PRIMARY KEY (account_id, security_id, day)
);
CREATE INDEX idx_holding_values_security ON holding_values(security_id, day);

-- Activity: Plaid investment transactions and manual entries. amount uses
-- Plaid's sign: positive is cash out of the account (a buy), negative is cash in.
CREATE TABLE investment_transactions (
    id                   SERIAL        PRIMARY KEY,
    account_id           INTEGER       NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    plaid_transaction_id TEXT          UNIQUE,
    security_id          INTEGER       REFERENCES securities(id) ON DELETE SET NULL,
    day                  DATE          NOT NULL,
    name                 TEXT          NOT NULL,
    type                 TEXT          NOT NULL,
    subtype              TEXT,
    quantity             NUMERIC(24,8),
    price                NUMERIC(20,6),
    amount               NUMERIC(16,2) NOT NULL,
    fees                 NUMERIC(16,2),
    source               TEXT          NOT NULL DEFAULT 'plaid' CHECK (source IN ('plaid', 'manual')),
    created_at           TIMESTAMPTZ   NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_inv_txn_account_day ON investment_transactions(account_id, day DESC);

DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'portfolio_runtime') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON users, plaid_items, accounts, securities, holdings,
            account_values, holding_values, investment_transactions TO portfolio_runtime;
        GRANT USAGE ON SEQUENCE users_id_seq, plaid_items_id_seq, accounts_id_seq, securities_id_seq,
            investment_transactions_id_seq TO portfolio_runtime;
        GRANT SELECT ON app_schema_versions TO portfolio_runtime;
    END IF;
END $$;
