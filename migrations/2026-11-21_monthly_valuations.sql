-- Switch saved valuations to one row per model per month, dated the 1st.
--
-- Until now a row was saved roughly daily (4,191 rows, 2023-11 to 2026-11,
-- from older EPS sources and fits). The app now saves one row per model per
-- finished month and recomputes any month missing one, so the irregular rows
-- are removed here and the app refills every month since 2023-11 consistently.
--
-- Everything is copied to a backup table first. Safe to run more than once:
-- the backup is made only once, and monthly rows (dated the 1st at midnight)
-- are kept.

CREATE TABLE IF NOT EXISTS earnings_backup_2026_11_21 AS TABLE earnings;

DELETE FROM earnings
WHERE event_time IS NULL
   OR event_time <> date_trunc('month', event_time);
