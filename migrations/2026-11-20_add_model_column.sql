-- Tag coefficients and saved valuations with the valuation model that produced them
-- (see app/services/valuation_models.py). Existing rows were all produced by the
-- linear model, so they take the default.
-- Safe to run more than once.

ALTER TABLE coefficients ADD COLUMN IF NOT EXISTS model VARCHAR NOT NULL DEFAULT 'linear';
ALTER TABLE earnings ADD COLUMN IF NOT EXISTS model VARCHAR NOT NULL DEFAULT 'linear';

-- The history chart and backfill look up rows by model and month.
CREATE INDEX IF NOT EXISTS earnings_model_event_time_idx ON earnings (model, event_time);
