# Sprint 05 — Verification Drills & Hardening

> **Status: DRAFT (2026-12-23).** US-506 and US-507 added by the Strategic PM. The PM to confirm which of the carried candidates fit around the January 7 day-job deadline.

**Dates:** Jan 3 – Jan 10, 2027 · **Capacity:** ~8 h (light week) · **Final demo:** January 18, 2027 (Sprint 6)
**Sprint Goal:** Prove on the real PCs that the Level 3.5 conduit loses nothing under backpressure, and that every test campaign can be traced to the exact image digests that produced its data.

**Entry condition:** US-406 done (all 5 `@sha256:` images deployed by the pipeline on PCs #2–#4). Both drills run on the live rig, not on PC #1.

**Definition of Done (every story):** `ruff check`, `ruff format --check` and `mypy --strict` clean; pytest green; new deps pinned `==`, ≥2 weeks old and added to `constraints.txt`; docs (`architecture.md`, `network.md`) kept in sync with any port/container change.

---

## US-506: Level 3.5 Backpressure & Zero-Loss Replay Drill · *3 h*
*As a reliability engineer, I want to see that an IT-side outage loses no plant data, so that the L3.5 conduit can be trusted.*

- [ ] Pause `it-ingestion` on PC #4 mid-run (`docker stop` for a clean disconnect, and separately `docker pause` for a frozen consumer) for a timed window while the plant keeps scanning
- [ ] Mosquitto buffering verified: the worker's persistent session (`clean_session=False`, QoS 1) makes the broker queue the missed scans on PC #3 (queue depth from `$SYS/broker/messages/stored` or the broker log)
- [ ] Respect the broker's queue limit: Mosquitto queues **1,000 messages per client by default** (`max_queued_messages`), about 16 minutes at one scan per second. Keep the outage shorter, or raise the limit in the baked `mosquitto.conf` and record the new figure
- [ ] Reconnect proves a contiguous `plc_heartbeat` across the gap (allowing for the 0–32767 wraparound)
- [ ] Zero duplicate `(tag, time)` rows. The primary key already makes re-delivery idempotent; the drill counts duplicates the worker discarded
- [ ] Original source timestamps preserved: `sensor_readings.time` equals each payload's `source_ts`, with `ingested_at - time` showing the outage length for the replayed rows only
- [ ] Results table (outage length, scans queued, scans replayed, gaps, duplicates) recorded here and in `architecture.md`, next to the US-403 store-and-forward note

## US-507: Campaign Traceability · *4 h*
*As a configuration manager, I want each test campaign tied to the exact image digests that ran it, so that any exported dataset can be reproduced.*

- [ ] New `test_campaigns` table (migration `003_campaigns.sql`, idempotent like 001/002): `campaign_id`, `started_at`, `ended_at`, and the five image digests (plant, gateway, broker, HMI, ingestion) as `name:tag@sha256:...`. `sensor_readings` and its `(tag, time)` primary key stay unchanged; campaigns join to readings by time window
- [ ] Digests recorded from what is actually running (the deploy job's refs, or `docker inspect` on each PC from PC #4), never typed by hand
- [ ] CLI exporter for one campaign: every reading in the window with timestamp (UTC), tag, value and engineering unit (from the tag map), its `GOOD`/`STALE` flag, and the campaign's `alarm_events`, together with the campaign's digests
- [ ] pytest: migration applies twice; static check that the PK of `sensor_readings` is unchanged; exporter output against the live schema (units match the tag map, quality flags and alarms present, digests are full `@sha256:` refs)

## Carried candidates (PM to choose for this sprint or Sprint 6)

- [ ] **US-504** Container healthchecks + `restart: unless-stopped` verified across a reboot of each PC (partly covered by the runbook's reboot test)
- [ ] **US-501** Alarm limits (HI/HIHI/LO/LOLO) in the PLC + HMI alarm banner + Grafana alert rules
- [ ] **US-502** Scenario injector: "helium leak", "loss of flow"
- [ ] **US-503** Mosquitto auth, OPC UA `Basic256Sha256` with certificates, credentials via secrets

---

## Session Log
