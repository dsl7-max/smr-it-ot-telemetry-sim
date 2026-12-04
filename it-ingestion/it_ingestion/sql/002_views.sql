-- Citadel analytics views (US-401). Idempotent: CREATE OR REPLACE VIEW, applied after 001_schema.sql.
-- Column names are the PLC tag names verbatim (quoted, so Postgres keeps the upper case).
-- Adding a tag = one more FILTER column here; sensor_readings itself never changes (PM Decision 3).

-- One row per stored scan (GOOD or STALE), one column per tag.
CREATE OR REPLACE VIEW v_readings_wide AS
SELECT
    time,
    max(quality) AS quality,
    max(plc_heartbeat) AS plc_heartbeat,
    max(value) FILTER (WHERE tag = 'REACTOR_POWER_PCT') AS "REACTOR_POWER_PCT",
    max(value) FILTER (WHERE tag = 'CORE_TEMP_C') AS "CORE_TEMP_C",
    max(value) FILTER (WHERE tag = 'HE_LOOP_PRESS_BAR') AS "HE_LOOP_PRESS_BAR",
    max(value) FILTER (WHERE tag = 'HE_FLOW_KGS') AS "HE_FLOW_KGS",
    max(value) FILTER (WHERE tag = 'VAULT_RAD_USVH') AS "VAULT_RAD_USVH",
    max(value) FILTER (WHERE tag = 'CONTROL_ROOM_RAD_USVH') AS "CONTROL_ROOM_RAD_USVH",
    max(value) FILTER (WHERE tag = 'FAULT_TRIGGER') AS "FAULT_TRIGGER",
    max(ingested_at) AS ingested_at
FROM sensor_readings
GROUP BY time;

-- The newest scan, plus how old it is (data freshness for the dashboard).
CREATE OR REPLACE VIEW v_latest_scan AS
SELECT
    w.*,
    extract(epoch FROM now() - w.time)::double precision AS age_s
FROM v_readings_wide AS w
WHERE w.time = (SELECT max(time) FROM sensor_readings);

-- Alarms whose most recent transition is RAISED.
CREATE OR REPLACE VIEW v_active_alarms AS
SELECT alarm, time AS raised_at, tag, value, message
FROM (
    SELECT DISTINCT ON (alarm) alarm, state, time, tag, value, message
    FROM alarm_events
    ORDER BY alarm, time DESC
) AS last_transition
WHERE state = 'RAISED';
