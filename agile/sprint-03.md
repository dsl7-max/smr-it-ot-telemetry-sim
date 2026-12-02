# Sprint 03 — Control Room OT Gateway (PC #3) & Enterprise IT Ingestion (PC #4)

> **Status: APPROVED by Strategic PM (2026-11-30)**, including all 5 design decisions below.

**Dates:** Nov 30 – Dec 6, 2026 (Sprint 2 closed early, so this pulls the backlog's Dec 7–13 slot forward) · **Capacity:** ~16 h · **MVP deadline:** Dec 31, 2026
**Sprint Goal:** Plant telemetry flows PC #2 → PC #3 gateway (OPC UA) → Mosquitto → across L3.5 → PC #4 ingestion → TimescaleDB, with stale-scan detection, idempotent storage, and digest-pinned images built in CI.

**Definition of Done (every story):** `ruff check`, `ruff format --check` and `mypy --strict` clean; pytest green; new deps pinned `==`, ≥2 weeks old and added to `constraints.txt`; docs (`architecture.md`, `network.md`) kept in sync with any port/container change.

**Execution order:** US-302 (schema is the contract) ∥ US-301 → US-303 → US-304

---

## US-301: OT Gateway on PC #3 (OPC UA → MQTT) · *5 h* ✅
*As a control-room engineer, I want plant tags published to MQTT so that IT can consume them without ever touching the plant network.*

- [x] `ot-gateway/` Python service (`python -m ot_gateway`) subscribes to the Virtual PLC over OPC UA (`opc.tcp://${PLANT_HOST}:4840/citadel/plant`), all 7 input tags + `FAULT_TRIGGER`. *(Design)* it subscribes to the heartbeat only as the scan trigger, then does one batch Read and accepts it only when every value shares one SourceTimestamp (same proof as `plant_probe`), so each message is exactly one scan
- [x] Publishes one JSON message per PLC scan to Mosquitto `:1883` (topics/payload per PM Decisions 1–2), carrying the PLC SourceTimestamp and heartbeat; contract documented in `docs/mqtt-schema.md`
- [x] Stale-scan detection: `PLC_HEARTBEAT_COUNT` unchanged for **3 scan periods** → publish a `STALE_SCAN` alarm event and mark telemetry quality `STALE`; clears when the heartbeat moves (wrap at 32767 and PLC restart handled). Runs on its own timer, so a lost OPC UA session also goes stale. While stale, one hold-last-value `STALE` message per scan period (gateway time). *(Added)* `VAULT_FAULT` raise/clear alarms on `FAULT_TRIGGER` edges
- [x] Reconnects to OPC UA and MQTT with backoff (1 to 30 s); MQTT last-will marks the gateway `offline` (retained); a clean shutdown publishes `offline` too. Stale state survives reconnects
- [x] Config via env (`PLANT_HOST`, `PLC_OPCUA_PORT`, `MQTT_HOST`, `MQTT_PORT`, `SCAN_SECONDS`, `STALE_SCANS`); injectable clock for deterministic stale-detection tests
- [x] pytest (20 tests): payload contract, stale detector (incl. wrap/restart), core publish decisions with fake clocks, config; live: in-process PLC → gateway (per-scan GOOD values equal the PLC image, fault alarm, frozen scan loop → `STALE_SCAN` + `STALE`, resume → cleared); and PLC → gateway → real Mosquitto → subscriber (online/offline retained status, telemetry, alarm). The unclean-disconnect last will is configured but not yet exercised by a test

## US-302: TimescaleDB Schema on PC #4 (DDL) · *2 h* ✅
*As a data engineer, I want an idempotent schema so that the database can be (re)built safely on every deploy.*

- [x] `it-ingestion/it_ingestion/sql/001_schema.sql`, safe to re-run (`IF NOT EXISTS`, `if_not_exists => TRUE`), applied in one transaction by `python -m it_ingestion.schema` (baked into the image, no bind mount; the US-303 worker will apply it at startup)
- [x] `sensor_readings` hypertable on `time` (1-day chunks), `PRIMARY KEY (tag, time)`, CHECKs on tag format, quality and heartbeat range, with a primary key that makes re-delivered messages collide (PM Decision 3)
- [x] `alarm_events` hypertable (`STALE_SCAN`, `VAULT_FAULT` × `RAISED`/`CLEARED`) with `PRIMARY KEY (alarm, state, time)`
- [x] Indexes for "latest value per tag" and time-range-by-tag queries; retention policy (raw 30 days) and compression after 7 days. The primary key's b-tree serves both reading queries; `alarm_events (time DESC)` for the operator view; alarms kept 365 days
- [x] pytest (12 tests): static idempotency checks, plus live against the digest-pinned TimescaleDB: applies twice, hypertables + policies present, duplicate reading/alarm absorbed by `ON CONFLICT DO NOTHING`, CHECKs reject bad rows, and re-apply after chunks are compressed

## US-303: IT Ingestion Worker on PC #4 (DML) · *5 h* ✅
*As an analyst, I want every scan stored exactly once so that dashboards and reports are trustworthy.*

- [x] `it-ingestion/` Python consumer (`python -m it_ingestion`) applies the schema first, then subscribes to `${CONTROL_ROOM_HOST}:1883` (QoS 1, persistent session) and batch-inserts into TimescaleDB `:5432` with `ON CONFLICT DO NOTHING` (7 rows per scan: 6 tags + `FAULT_TRIGGER` 0/1). Reconnects to MQTT and Postgres with backoff (1 to 30 s), holding the batch while the DB is down; a clean stop flushes the buffer (gives up after 10 s if the DB is unreachable, counting dropped rows)
- [x] Batching by size or time (e.g. 100 rows / 1 s), whichever comes first; malformed or wrong-schema messages are logged and counted, never crash the worker
- [x] Unit tests (36): contract validation against payloads built by the gateway's own `payload.py`, 29 malformed cases, row mapping, batching by size/time/shutdown, config
- [x] End-to-end integration test (CI, containers): PLC → gateway → Mosquitto → worker → TimescaleDB, including a vault radiation fault (`VAULT_FAULT` alarm row, `FAULT_TRIGGER`=1, `VAULT_RAD_USVH` spike) and a malformed message that is skipped; replaying every captured message adds no rows. Plus a DB-reconnect test

## US-304: Containerize & Digest-Pin Gateway and Ingestion · *3 h* ✅
*As a configuration manager, I want both services shipped like the plant image so that every node runs exactly what CI tested.*

- [x] Non-root, multi-stage, wheels-only Dockerfiles for `ot-gateway` and `it-ingestion` (same pattern as `simulators/Dockerfile`, locked by `constraints.txt`), with healthchecks (heartbeat file on the `/tmp` tmpfs, touched on each publish / while subscribed; neither service listens on a port). Compose services enabled with read-only rootfs, `cap_drop: ALL`, `no-new-privileges`
- [x] CI builds both, runs a full container pipeline smoke test (plant → gateway → Mosquitto → worker → TimescaleDB: healthy, uid 10001, ≥ 5 scans × 7 rows, clean-stop flush with 0 rows dropped), and on `main` publishes to `ghcr.io/<owner>/citadel-ot-gateway` and `…/citadel-it-ingestion`
- [x] Compose files reference them as `${…_IMAGE}` pinned `name:tag@sha256:…` in `docker-compose.control-room.yml` and `docker-compose.enterprise-it.yml`, digests recorded in `deploy/.env.example` (all three images from green run `4c6f2c9`)
- [x] `docs/architecture.md` inventory updated

---

## PM Decisions (approved 2026-11-30)

1. ✅ **MQTT topics:** `citadel/plant/telemetry` (one message per scan with all tags), `citadel/plant/alarms` (alarm events), `citadel/gateway/status` (retained `online`/`offline`, set as last-will). This replaces the backlog's per-tag `citadel/<area>/<tag>`: a per-scan message keeps one scan atomic (the property `plant_probe` proves) and maps one-to-one to a DB batch.
2. ✅ **Payload (scan-atomic JSON):** `{"schema": 1, "source_ts": "<PLC SourceTimestamp, UTC ISO-8601>", "plc_heartbeat": 1234, "quality": "GOOD"|"STALE", "tags": {"CORE_TEMP_C": 750.1, ...}, "fault_active": false}`. QoS 1 (at-least-once); duplicates are absorbed by the DB key.
3. ✅ **Table shape: narrow** `sensor_readings(time timestamptz, tag text, value double precision, quality text, plc_heartbeat int, ingested_at timestamptz)`, PK `(tag, time)`, where `time` is the PLC SourceTimestamp. The tag names stay identical as **values** in `tag` rather than as column names, so adding a tag needs no DDL change (a wide SQL view is added in Sprint 4) and Postgres's lower-casing of unquoted identifiers is avoided. The heartbeat is not part of the key because it wraps at 32767 and resets when the PLC restarts.
4. ✅ **Gateway source protocol: OPC UA** (subscriptions, typed values, source timestamps) instead of Modbus; updated `architecture.md`/`network.md` wording (no firewall change: PC #3 → PC #2 :4840 is already flow F8). Modbus stays for `plant_probe` and legacy demos.
5. ✅ **Libraries (pinned, ≥2 weeks old):** `aiomqtt==2.5.1` (+ `paho-mqtt==2.2.0`) and `psycopg[binary]==3.3.9`, in per-service `ot-gateway/requirements.txt` and `it-ingestion/requirements.txt` so the plant image stays lean; `aiomqtt` (asyncio MQTT, fits asyncua) and `psycopg[binary]` 3 (async, fast batch inserts). Mosquitto stays anonymous until US-503.

## Backlog alignment

The PM's numbering replaces the backlog's Sprint 3 list: old US-302 (MQTT schema doc) folds into US-301/PM Decisions 1–2, old US-304 (migration + rollups) into US-302 (1-minute continuous aggregate deferred to Sprint 4 with Grafana), old US-305 (end-to-end across L3.5 on real PCs) stays with US-406, and old US-306 (tests) is part of each story.

## Risks

- **Library churn:** `aiomqtt` and `psycopg` APIs are pinned before code is written (same approach as US-207).
- **CI time:** the end-to-end test needs TimescaleDB + Mosquitto containers; keep it to one job and reuse the compose files.

---

## Session Log

- **2026-11-30 (Planning):** Drafted Sprint 3 from the PM directive: 4 stories (~15 h) covering the OPC UA → MQTT gateway with stale-scan detection, an idempotent TimescaleDB schema, a batching ingestion worker with `ON CONFLICT DO NOTHING`, and digest-pinned images for both services. Next: PM answers on the 5 design questions, then start US-301 (and US-302 in parallel).
- **2026-11-30 (Session 1):** Closed US-302 (idempotent TimescaleDB schema: `sensor_readings` and `alarm_events` hypertables, compression and retention policies) and US-301 (OPC UA → MQTT gateway with scan-atomic payloads, timer-driven stale-scan detection, fault alarms, retained status with last will, and reconnect/backoff), with `docs/mqtt-schema.md` as the contract and 32 new tests (200 total) passing ruff, format and mypy --strict. CI now starts the digest-pinned TimescaleDB and Mosquitto images so the live tests run on every push (green on `58931cc`); next: US-303 (ingestion worker) then US-304 (images).
- **2026-12-01 (Session 2):** Closed US-303: the ingestion worker validates every MQTT message against the contract, maps each scan to 7 rows, batch-inserts idempotently with reconnect and a flush on shutdown, and is proven end to end from the Virtual PLC to TimescaleDB (fault spike and replay included); 38 new tests, 238 passing with ruff, format and mypy --strict clean (CI green on `e3e06a0`). Next: US-304 (containerize the gateway and worker, publish to ghcr.io, digest-pin both).
- **2026-12-01 (Session 2, close):** Closed US-304 and Sprint 3: the gateway and ingestion worker ship as non-root, healthchecked images that CI smoke-tests as a full container pipeline (PLC → gateway → MQTT → worker → TimescaleDB) and publishes to ghcr.io alongside the plant image, all three pinned by digest from green run `4c6f2c9`. Next: Sprint 4 (Grafana dashboards on TimescaleDB, PC #4 runner and jump-host deploy in US-406, FactoryTalk Optix HMI).
