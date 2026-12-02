# MQTT Contract — OT Gateway (PC #3) → IT Ingestion (PC #4)

> Source of truth: `ot-gateway/ot_gateway/payload.py` (unit-tested). Approved by the Strategic PM 2026-11-30 (Sprint 3, PM Decisions 1–2).

Broker: Mosquitto on PC #3 `10.10.0.20:1883`. PC #4 initiates the connection and subscribes (flow F5 in [`network.md`](network.md)); this is IT-initiated TCP, **not** a data diode. Anonymous until US-503.

| Topic | QoS | Retained | Published when |
|-------|-----|----------|----------------|
| `citadel/plant/telemetry` | 1 | no | Every PLC scan (heartbeat change), plus one `STALE` hold-last-value message per scan period while stale |
| `citadel/plant/alarms` | 1 | no | Alarm raise/clear transitions |
| `citadel/gateway/status` | 1 | **yes** | `online` on connect; `offline` on clean shutdown **and** as the MQTT last will (unclean disconnect) |

QoS 1 is at-least-once delivery: a message can arrive twice. Consumers must be idempotent; the DB keys (`docs/architecture.md`, US-302) absorb duplicates with `ON CONFLICT DO NOTHING`.

All payloads are compact UTF-8 JSON with a `"schema": 1` version field. Timestamps are RFC 3339 UTC with microseconds (`2026-11-30T12:00:00.000000Z`). NaN/Infinity are never sent.

## Telemetry (one PLC scan)

```json
{"fault_active":false,"plc_heartbeat":1234,"quality":"GOOD","schema":1,
 "source_ts":"2026-11-30T12:00:00.000000Z",
 "tags":{"CONTROL_ROOM_RAD_USVH":0.201,"CORE_TEMP_C":750.12,"HE_FLOW_KGS":90.03,
         "HE_LOOP_PRESS_BAR":70.01,"REACTOR_POWER_PCT":99.96,"VAULT_RAD_USVH":1.52}}
```

| Field | Meaning |
|-------|---------|
| `source_ts` | PLC SourceTimestamp of the scan (all values share it; the gateway re-reads until they do). For `STALE` messages: gateway time |
| `plc_heartbeat` | `PLC_HEARTBEAT_COUNT` (0–32767, wraps; resets on PLC restart, so it is **not** a key) |
| `quality` | `GOOD` = fresh scan · `STALE` = heartbeat unchanged for ≥ 3 scan periods; values are the last known ones |
| `tags` | The 6 plant tags, names identical to the PLC tag map ([`tag-map.md`](tag-map.md)), engineering units |
| `fault_active` | `FAULT_TRIGGER` (vault radiation fault) |

## Alarm event

```json
{"alarm":"STALE_SCAN","message":"PLC_HEARTBEAT_COUNT unchanged for 3 scans","schema":1,
 "state":"RAISED","tag":"PLC_HEARTBEAT_COUNT","time":"2026-11-30T12:00:03.000000Z","value":1234}
```

| `alarm` | `tag` | Raised | Cleared | `time` |
|---------|-------|--------|---------|--------|
| `STALE_SCAN` | `PLC_HEARTBEAT_COUNT` | heartbeat unchanged for 3 scan periods (PLC hung, or OPC UA session lost) | heartbeat moves again | raise: gateway time · clear: PLC scan time |
| `VAULT_FAULT` | `FAULT_TRIGGER` | fault goes active (also on gateway start if already active) | fault clears | PLC scan time |

## Gateway status (retained)

```json
{"schema":1,"state":"online"}
```

## Consumer: IT ingestion worker (PC #4, US-303)

`python -m it_ingestion` applies the schema, then subscribes to telemetry and alarms (QoS 1, persistent session `clean_session=False`, so the broker queues messages while the worker restarts). Each telemetry message becomes 7 `sensor_readings` rows (6 tags + `FAULT_TRIGGER` as 0/1, heartbeat in its own column); each alarm one `alarm_events` row. Rows are batch-inserted (100 rows or 1 s) with `ON CONFLICT DO NOTHING`. Messages that break this contract are logged and counted, never inserted. The worker acks on receipt, so a crash (not a clean stop) can lose at most the current batch.
