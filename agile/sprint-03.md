# Sprint 03 — Control Room OT Gateway (PC #3) & Enterprise IT Ingestion (PC #4)

> **Status: DRAFT (2026-11-30).** Stories set by the Strategic PM; the design questions below need answers before US-301 starts.

**Dates:** Nov 30 – Dec 6, 2026 (Sprint 2 closed early, so this pulls the backlog's Dec 7–13 slot forward) · **Capacity:** ~16 h · **MVP deadline:** Dec 31, 2026
**Sprint Goal:** Plant telemetry flows PC #2 → PC #3 gateway (OPC UA) → Mosquitto → across L3.5 → PC #4 ingestion → TimescaleDB, with stale-scan detection, idempotent storage, and digest-pinned images built in CI.

**Definition of Done (every story):** `ruff check`, `ruff format --check` and `mypy --strict` clean; pytest green; new deps pinned `==`, ≥2 weeks old and added to `constraints.txt`; docs (`architecture.md`, `network.md`) kept in sync with any port/container change.

**Execution order:** US-302 (schema is the contract) ∥ US-301 → US-303 → US-304

---

## US-301: OT Gateway on PC #3 (OPC UA → MQTT) · *5 h*
*As a control-room engineer, I want plant tags published to MQTT so that IT can consume them without ever touching the plant network.*

- [ ] `ot-gateway/` Python service subscribes to the Virtual PLC over OPC UA (`opc.tcp://${PLANT_HOST}:4840/citadel/plant`), all 7 input tags + `FAULT_TRIGGER`
- [ ] Publishes one JSON message per PLC scan to Mosquitto `:1883` (topics/payload per Design Question 1–2), carrying the PLC SourceTimestamp and heartbeat
- [ ] Stale-scan detection: `PLC_HEARTBEAT_COUNT` unchanged for **3 scan periods** → publish a `STALE_SCAN` alarm event and mark telemetry quality `STALE`; clears when the heartbeat moves (wrap at 32767 handled)
- [ ] Reconnects to OPC UA and MQTT with backoff; MQTT last-will marks the gateway `offline`
- [ ] Config via env (`PLANT_HOST`, `MQTT_HOST`, `MQTT_PORT`, `SCAN_SECONDS`); injectable clock for deterministic stale-detection tests
- [ ] pytest: payload building, stale detector (incl. wrap), and an in-process PLC → gateway → broker test

## US-302: TimescaleDB Schema on PC #4 (DDL) · *2 h*
*As a data engineer, I want an idempotent schema so that the database can be (re)built safely on every deploy.*

- [ ] `it-ingestion/sql/*.sql` init scripts, safe to re-run (`IF NOT EXISTS`, `if_not_exists => TRUE`)
- [ ] `sensor_readings` hypertable on `time` with a primary key that makes re-delivered messages collide (Design Question 3)
- [ ] `alarm_events` table (stale scan, fault on/off) with a natural primary key for idempotent inserts
- [ ] Indexes for "latest value per tag" and time-range-by-tag queries; retention policy (raw 30 days) and compression after 7 days
- [ ] pytest: scripts apply twice against a real TimescaleDB container without error

## US-303: IT Ingestion Worker on PC #4 (DML) · *5 h*
*As an analyst, I want every scan stored exactly once so that dashboards and reports are trustworthy.*

- [ ] `it-ingestion/` Python consumer subscribes to `${CONTROL_ROOM_HOST}:1883` (QoS 1) and batch-inserts into TimescaleDB `:5432` with `ON CONFLICT DO NOTHING`
- [ ] Batching by size or time (e.g. 100 rows / 1 s), whichever comes first; malformed or wrong-schema messages are logged and counted, never crash the worker
- [ ] Unit tests: payload parsing/validation and row mapping (broker and DB faked)
- [ ] End-to-end integration test (CI, containers): PLC → gateway → Mosquitto → worker → TimescaleDB; replaying the same messages adds no rows

## US-304: Containerize & Digest-Pin Gateway and Ingestion · *3 h*
*As a configuration manager, I want both services shipped like the plant image so that every node runs exactly what CI tested.*

- [ ] Non-root, multi-stage, wheels-only Dockerfiles for `ot-gateway` and `it-ingestion` (same pattern as `simulators/Dockerfile`), with healthchecks
- [ ] CI builds both, runs the end-to-end test against the containers, and on `main` publishes to `ghcr.io/<owner>/citadel-ot-gateway` and `…/citadel-it-ingestion`
- [ ] Compose files reference them as `${…_IMAGE}` pinned `name:tag@sha256:…` in `docker-compose.control-room.yml` and `docker-compose.enterprise-it.yml`, digests recorded in `deploy/.env.example`
- [ ] `docs/architecture.md` inventory updated

---

## Design Questions (answer before US-301)

1. **MQTT topics.** Recommended: `citadel/plant/telemetry` (one message per scan with all tags), `citadel/plant/alarms` (alarm events), `citadel/gateway/status` (retained `online`/`offline`, set as last-will). This replaces the backlog's per-tag `citadel/<area>/<tag>`: a per-scan message keeps one scan atomic (the property `plant_probe` proves) and maps one-to-one to a DB batch.
2. **Payload.** Recommended JSON: `{"schema": 1, "source_ts": "<PLC SourceTimestamp, UTC ISO-8601>", "plc_heartbeat": 1234, "quality": "GOOD"|"STALE", "tags": {"CORE_TEMP_C": 750.1, ...}, "fault_active": false}`. QoS 1 (at-least-once); duplicates are absorbed by the DB key.
3. **Table shape.** Recommended: **narrow** `sensor_readings(time timestamptz, tag text, value double precision, quality text, plc_heartbeat int, ingested_at timestamptz)`, PK `(tag, time)`, where `time` is the PLC SourceTimestamp. The tag names stay identical as **values** in `tag` rather than as column names, so adding a tag needs no DDL change and Postgres's lower-casing of unquoted identifiers is avoided. The heartbeat is not part of the key because it wraps at 32767 and resets when the PLC restarts.
4. **Gateway source protocol.** The PM directive uses **OPC UA** (subscriptions, typed values, source timestamps); the current docs say the gateway polls Modbus. Recommended: adopt OPC UA and update `architecture.md`/`network.md` wording (no firewall change: PC #3 → PC #2 :4840 is already flow F8). Modbus stays for `plant_probe` and legacy demos.
5. **Libraries (pinned, ≥2 weeks old):** `aiomqtt` (asyncio MQTT, fits asyncua) and `psycopg[binary]` 3 (async, fast batch inserts). Mosquitto stays anonymous until US-503.

## Backlog alignment

The PM's numbering replaces the backlog's Sprint 3 list: old US-302 (MQTT schema doc) folds into US-301/Design Questions 1–2, old US-304 (migration + rollups) into US-302 (1-minute continuous aggregate deferred to Sprint 4 with Grafana), old US-305 (end-to-end across L3.5 on real PCs) stays with US-406, and old US-306 (tests) is part of each story.

## Risks

- **Library churn:** `aiomqtt` and `psycopg` APIs are pinned before code is written (same approach as US-207).
- **CI time:** the end-to-end test needs TimescaleDB + Mosquitto containers; keep it to one job and reuse the compose files.

---

## Session Log

- **2026-11-30 (Planning):** Drafted Sprint 3 from the PM directive: 4 stories (~15 h) covering the OPC UA → MQTT gateway with stale-scan detection, an idempotent TimescaleDB schema, a batching ingestion worker with `ON CONFLICT DO NOTHING`, and digest-pinned images for both services. Next: PM answers on the 5 design questions, then start US-301 (and US-302 in parallel).
