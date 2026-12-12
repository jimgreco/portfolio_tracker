-- Index tracking for manual accounts: an account may follow a ticker (e.g. SPY)
-- from a reference date, and its value between recorded values is estimated as
-- recorded value x (close now / close on the reference date).
ALTER TABLE accounts ADD COLUMN track_ticker   TEXT;
ALTER TABLE accounts ADD COLUMN track_ref_date DATE;   -- NULL: the day of the latest recorded value

-- Daily closes for tracking tickers (dividend-adjusted where the source gives
-- it). Market data, not user data: shared by every account that tracks a ticker.
CREATE TABLE index_prices (
    ticker     TEXT          NOT NULL,
    day        DATE          NOT NULL,
    close      NUMERIC(20,6) NOT NULL CHECK (close > 0),
    updated_at TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
    PRIMARY KEY (ticker, day)
);

DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'portfolio_runtime') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON index_prices TO portfolio_runtime;
    END IF;
END $$;
