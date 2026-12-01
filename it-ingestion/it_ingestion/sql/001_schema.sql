-- Citadel TimescaleDB schema (US-302). Idempotent: safe to apply on every deploy / worker start.
-- Contract: tag names are stored verbatim (UPPER_SNAKE + unit suffix, identical to the PLC tag map);
-- time = PLC SourceTimestamp (UTC) from the MQTT payload, so a re-delivered message collides on the key.

CREATE EXTENSION IF NOT EXISTS timescaledb;

-- ---------------------------------------------------------------------------------------------
-- sensor_readings: narrow (one row per tag per PLC scan)
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS sensor_readings (
    time          timestamptz      NOT NULL,
    tag           text             NOT NULL CHECK (tag ~ '^[A-Z][A-Z0-9_]*$'),
    value         double precision NOT NULL,
    quality       text             NOT NULL CHECK (quality IN ('GOOD', 'STALE')),
    plc_heartbeat integer          NOT NULL CHECK (plc_heartbeat BETWEEN 0 AND 32767),
    ingested_at   timestamptz      NOT NULL DEFAULT now(),
    -- (tag, time) is the idempotency key for ON CONFLICT DO NOTHING, and its b-tree also serves
    -- "latest value per tag" (backward scan) and time-range-by-tag queries.
    PRIMARY KEY (tag, time)
);

SELECT create_hypertable('sensor_readings', by_range('time', INTERVAL '1 day'), if_not_exists => TRUE);

-- ---------------------------------------------------------------------------------------------
-- alarm_events: raise/clear transitions published by the OT gateway
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS alarm_events (
    time        timestamptz      NOT NULL,
    alarm       text             NOT NULL CHECK (alarm IN ('STALE_SCAN', 'VAULT_FAULT')),
    state       text             NOT NULL CHECK (state IN ('RAISED', 'CLEARED')),
    tag         text             NOT NULL CHECK (tag ~ '^[A-Z][A-Z0-9_]*$'),
    value       double precision,
    message     text             NOT NULL DEFAULT '',
    ingested_at timestamptz      NOT NULL DEFAULT now(),
    PRIMARY KEY (alarm, state, time)
);

SELECT create_hypertable('alarm_events', by_range('time', INTERVAL '7 days'), if_not_exists => TRUE);

-- Operator view: "what happened recently", newest first.
CREATE INDEX IF NOT EXISTS alarm_events_time_idx ON alarm_events (time DESC);

-- ---------------------------------------------------------------------------------------------
-- Compression (raw readings older than 7 days) and retention (raw 30 days, alarms 1 year)
-- ---------------------------------------------------------------------------------------------
DO $$
BEGIN
    -- Changing compression settings is refused once chunks are compressed, so only set them once.
    IF NOT EXISTS (
        SELECT 1 FROM timescaledb_information.hypertables
        WHERE hypertable_name = 'sensor_readings' AND compression_enabled
    ) THEN
        ALTER TABLE sensor_readings SET (
            timescaledb.compress,
            timescaledb.compress_segmentby = 'tag',
            timescaledb.compress_orderby = 'time DESC'
        );
    END IF;
END
$$;

SELECT add_compression_policy('sensor_readings', INTERVAL '7 days', if_not_exists => TRUE);
SELECT add_retention_policy('sensor_readings', INTERVAL '30 days', if_not_exists => TRUE);
SELECT add_retention_policy('alarm_events', INTERVAL '365 days', if_not_exists => TRUE);
