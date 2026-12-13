-- Watches: a manual holding may name a watch by brand and reference number
-- (e.g. Rolex 126610LN), so its price can be looked up from market data.
ALTER TABLE securities ADD COLUMN brand     TEXT;
ALTER TABLE securities ADD COLUMN reference TEXT;
ALTER TABLE securities ADD COLUMN price_source TEXT;   -- where close_price came from, e.g. 'manual', 'watch-market'
