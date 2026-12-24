# Sprint 04 — Executive Dashboards, Operator HMI & Workshop Rollout

> **Status: DIRECTED by Strategic PM (2026-12-03).** Priority order: US-401 → US-403 → US-402 → US-406 (dashboards live on PC #1 before the workshop PCs are unboxed).

**Dates:** Dec 3, 2026 – Jan 2, 2027 (extended for US-406 on 2026-12-23; Sprint 3 closed early) · **Capacity:** ~18 h · **Targets (re-baselined 2026-12-23):** US-406 by January 2, 2027; final demo (Sprint 6) January 18, 2027
**Sprint Goal:** Live Citadel dashboards in Grafana (provisioned as code) fed by the full container chain, digest-pinned images proven pullable from ghcr.io with measured end-to-end latency, the Optix operator HMI on PC #3, and one `git push` deploying all three stacks to the workshop PCs.

**Definition of Done (every story):** `ruff check`, `ruff format --check` and `mypy --strict` clean; pytest green; new deps pinned `==`, ≥2 weeks old and added to `constraints.txt`; docs (`architecture.md`, `network.md`) kept in sync with any port/container change.

---

## US-401: Grafana Provisioned as Code + Wide SQL View · *5 h* ✅
*As an executive or analyst, I want live dashboards that rebuild themselves from the repo so that every PC #4 deploy shows the same, reviewed views.*

- [x] `it-ingestion/it_ingestion/sql/002_views.sql`, idempotent (`CREATE OR REPLACE VIEW`), applied by `it_ingestion.schema` after `001_schema.sql` (so the worker installs it at startup): `v_readings_wide` (one row per scan, one column per tag, names identical to the tag map), `v_latest_scan`, `v_active_alarms`
- [x] pytest: static (views use `OR REPLACE`, every PLC tag has a column) and live (pivot correct, latest scan, active alarms follow RAISED/CLEARED, apply twice); dashboard tests: every panel uses the provisioned datasource, names only real tags, and every panel query runs against the live schema)
- [x] `/deploy/grafana/provisioning/`: TimescaleDB datasource (password from the environment, never committed) and a dashboard provider; dashboard JSON in `/deploy/grafana/dashboards/`
- [x] Citadel dashboard: Executive KPI gauges (power, core temp, helium pressure/flow, data freshness), reactor and helium-loop trends, two-zone radiation shielding comparison (vault vs control room), stale-data and vault-fault alarm panels; set as Grafana home
- [x] Wired into `deploy/docker-compose.enterprise-it.yml` (Grafana stays SHA-256 pinned)
- [x] Local smoke on PC #1: full chain `plant → ot-gateway → mosquitto → it-ingestion → timescaledb → grafana`, dashboard live at `http://localhost:3000` (datasource health OK, latest scan about 2 s old)

## US-403: Digest Pull & End-to-End Latency Check · *2 h* ✅
*As a configuration manager, I want proof that the pinned images are exactly what runs, and how fast an event reaches the dashboard.*

- [x] Pull all three `@sha256:` refs from `deploy/.env.example` straight from ghcr.io (anonymous once the packages are public) and run the chain from them with `--pull never`. Anonymous pulls verified (after `docker logout`, digest matched, uid 10001). Pins moved from `sha-4c6f2c9` to `sha-3ef0918`, because the older ingestion image predates `002_views.sql`; the whole chain ran healthy from the new pins
- [x] Measure and document end-to-end latency: PLC fault trigger → `alarm_events` row → Grafana panel update (budget: PLC scan + batch window + dashboard refresh). 10 cycles: trigger → DB and → Grafana query 1.96 s median / 2.38 s max; on screen ≤ 3.4 s; steady state p95 1.54 s (`architecture.md`, README)

## US-402: Widescreen Operator HMI on PC #3 · *6 h*
*As a reactor operator, I want a widescreen HMI on the control-room PC so that I can watch and drive the plant over OPC UA.*

> **PM pivot (2026-12-12):** Rockwell's download portal has a server-side Auth0 `post_logout_redirect_uri` defect (support ticket open), so US-402 ships as a version-controlled, containerised operator HMI in `control-room/hmi/`. FactoryTalk Optix stays an **optional future OPC UA client**; the Optix rows below are deferred until Rockwell resolves the ticket (the binding checklist and `hmi_preflight` stay ready for it).

- [x] `control-room/hmi/` (`citadel_hmi`): OPC UA client to the Virtual PLC (nodes resolved by browse path from the tag map, 0.5 s polls, reconnect with backoff, comms lost when the heartbeat stalls 3 s) and a stdlib asyncio web server (no new dependencies, only the already-locked `asyncua`)
- [x] Dark-mode console for the 34-inch 3440 × 1440 display: power, core temp, He pressure and He flow gauges; two-layer shielding panels (`VAULT_RAD_USVH` vs `CONTROL_ROOM_RAD_USVH`, log bars, 60 s trends, shielding factor); a flashing alarm banner for the vault fault and for lost comms
- [x] Operator controls: `POWER_SETPOINT_PCT` slider, number field and APPLY (OPC UA write; the PLC's `BadOutOfRange` is shown), **TRIGGER VAULT FAULT** (with a confirm dialog) and **CLEAR FAULT** (OPC UA method calls), plus an action log. POSTs need JSON from the same origin (a CSRF guard), and the page runs under a strict `'self'` CSP with nothing loaded from outside
- [x] Image `citadel-control-hmi`: non-root uid 10001, read-only rootfs, all capabilities dropped, `/healthz` HEALTHCHECK; service `control-hmi` on :8080 in `docker-compose.control-room.yml` (`HMI_IMAGE` digest pin); built, smoke-tested against the plant container and published by CI; pinned as `sha-2515e21@sha256:fe9b2974…` in `deploy/.env.example` (anonymous pull by digest + `--pull never` run verified)
- [x] PC #3 firewall: inbound 8080 blocked from the OT subnet (local display only, X6); `architecture.md`, `network.md` and the operator cheat sheet updated
- [x] Tests: 85 new (ruff, `mypy --strict` clean): pure state/alarms/parsing, HTTP limits and CSRF guard, loopback against an in-process PLC (reads, write + `BadOutOfRange`, both methods, PLC loss → comms lost + 503, reconnect), plus a container smoke test. Local smoke on PC #1: `http://localhost:8080` live, uid 10001, read-only, all actions round-trip
- [x] Server-side preflight `simulators/hmi_preflight.py` (+15 tests): the binding checklist checked from the client side (browse paths, data types, access, setpoint write/`BadOutOfRange`, heartbeat window, fault methods); binding-checklist test now survives ticked `[x]` rows
- [ ] *(Deferred, optional)* Optix project for the 34" curved display, versioned in `/control-room/optix/` with export/import notes
- [ ] *(Deferred, optional)* Optix bound to the Virtual PLC over OPC UA, with setpoint and fault buttons (the containerised HMI covers both today)

## US-406: Workshop Hardware Provisioning & Jump-Host CD · *5 h* · target January 2, 2027
*As the platform owner, I want the four workshop PCs wired and deployed from one `git push`.*

> **Site 1 (now):** basement office (PC #1 dev; PC #4 dual-NIC Enterprise IT and jump-host in the closet nook) and the adjacent hallway (PC #2 Plant Floor and PC #3 34-inch curved Control Room HMI behind the offline R8000, `10.10.0.0/24`). Moving to the detached workshop is an optional later step, once everything runs cleanly. **Done means:** hardware provisioned, and all 5 `@sha256:` images (plant, gateway, broker, HMI, ingestion) deployed by the pipeline and verified on their PCs.
> **PC #5 (optional):** spare PC as a read-only executive Grafana viewer on `192.168.1.0/24` (browser only, `http://192.168.1.244:3000`, no OT access, no container changes; already covered by flow F3).

> **Step-by-step checklist:** [`docs/workshop-provisioning-runbook.md`](../docs/workshop-provisioning-runbook.md) (Windows prep → R8000 cutover → firewall → runner and live smoke test).

- [ ] Offline Netgear R8000 setup for the OT segment (10.10.0.0/24, no WAN)
- [ ] `deploy/setup-firewall.ps1` applied and `-VerifyOnly` PASS on PCs #2 (`Plant`), #3 (`ControlRoom`), #4 (`EnterpriseIT`); `docs/network.md` §7 matrix recorded, including the negative checks (PC #4 ↛ PC #2)
- [ ] `plant_probe` from PC #3 → PC #2 PASS (same scan), table recorded here
- [x] `deploy.yml` reworked for the jump-host flow (`deploy/deploy-stack.ps1`: digest pull → save/load over SSH → digest check on target → `--pull never --wait`), Mosquitto config baked into its own image, contract tests in `deploy/tests/`; rehearsed on PC #1 against an isolated Docker daemon (Plant + Control Room healthy; SSH leg not yet exercised)
- [ ] One self-hosted runner registered on PC #4 (`self-hosted, windows, enterprise-it`), detailed sub-tasks in `backlog.md`
- [ ] Secrets/variables configured and `RUNNERS_READY=true`; one push deploys all three stacks healthy

---

## Backlog alignment

The PM's numbering replaces the backlog's Sprint 4 list: old US-403 (Grafana) is now US-401, old US-404 (latency) folds into US-403 together with the digest-pull check, old US-401/US-402 (Optix project + versioning) merge into US-402, and US-406 keeps its number and sub-tasks.

## Risks

- **Grafana provisioning on the air-gapped deploy:** PC #4 is IT-side (it hosts the runner), so its compose file may use repo files; if Grafana moves behind the jump-host later, bake the provisioning into an image like Mosquitto (US-406).
- **Optix licensing / trial limits** on PC #3 may constrain project size or runtime duration.
- **Hardware unknowns:** NIC naming, Windows firewall profiles and Docker on PCs #2/#3 (Desktop vs WSL engine) are first touched this sprint.

---

## Session Log
- **2026-12-03 (Session 1):** Drafted Sprint 4 and closed US-401: `002_views.sql` (wide, latest-scan and active-alarm views) applied by the worker, Grafana datasource and the *Citadel Plant Overview* dashboard provisioned from `deploy/grafana/`, and the full six-container chain verified live on PC #1 (CI green on `0bc6132`; fault trigger and reset seen on the dashboard). Next: US-403 (pull the three pinned images from ghcr.io and measure fault-to-panel latency).
- **2026-12-03 (Session 1, cont.):** Closed US-403: all three images pulled anonymously from the now-public ghcr.io packages by digest (pins bumped to `sha-3ef0918` so the views ship), the chain ran from them with `--pull never`, and fault-to-dashboard latency measured at 1.96 s median (2.38 s max) with store-and-forward confirmed (19 queued scans delivered, none lost); CI green on `54af3db`. Next: US-402 (FactoryTalk Optix HMI on PC #3).
- **2026-12-03 (Session 1, close):** Scaffolded US-402 in `control-room/optix/`: OPC UA connection guide (local `localhost` and workshop `10.10.0.10` endpoints), a widget-to-node/method binding checklist that pytest keeps in sync with the PLC tag map, and Git commit/ignore and air-gap export notes (CI green on `47ad234`). Next session: install FactoryTalk Optix Studio, create `CitadelHMI` and work through the checklist.
- **2026-12-08 (Session 2):** Optix Studio is still not installed on PC #1, so US-402 advanced server-side: `simulators/hmi_preflight.py` checks the Virtual PLC against the Optix binding checklist as a client would (all 11 rows plus setpoint rejection and heartbeat window; runs on PC #3 from the plant image), and the checklist test now accepts ticked rows. Next: install FactoryTalk Optix Studio, run the preflight, then build `CitadelHMI` against the checklist (CI green on `10b46bd`).
- **2026-12-12 (Session 3):** After the PM pivot (Rockwell download-portal sign-in defect, ticket open), US-402 shipped as a containerised widescreen operator HMI (`control-room/hmi`, :8080) with OPC UA reads, setpoint writes (showing the PLC's `BadOutOfRange`) and `TriggerFault`/`ClearFault`, verified live on PC #1, smoke-tested in CI and pinned as `HMI_IMAGE` `sha-2515e21@sha256:fe9b…` (CI green on `2515e21`; the first run's ghcr push failed transiently). Next: US-406 (workshop hardware and jump-host CD), with FactoryTalk Optix as an optional later OPC UA client.
- **2026-12-12 (Session 4):** Built the software half of US-406: CI-published digests now flow straight to a single PC #4 deploy job running `deploy/deploy-stack.ps1`, the broker config is baked into `citadel-mosquitto`, and a rehearsal into an isolated Docker daemon showed that the planned save-by-digest flow loses the image name (fixed by saving by tag and re-checking the digest); CI green on `43fb158` at the second attempt (the first stopped at the ghcr.io publish step) and `BROKER_IMAGE` pinned to `sha-43fb158@sha256:11b5…`. Next: hardware (R8000, static IPs, firewall, SSH keys, PC #4 runner), then set `RUNNERS_READY=true`.
- **2026-12-12 (Session 4, cont.):** Wrote `docs/workshop-provisioning-runbook.md`, a four-phase gated checklist for bringing PCs #2, #3 and #4 from long-term storage to the first live deploy (Docker Desktop with auto-login chosen for the OT PCs, per the PM). Next: run Phase 1 on the three PCs and fill in the runbook's evidence table; time sync for the air-gapped PCs is an open decision for the PM.
- **2026-12-23 (Session 5):** Re-baselined per the PM: US-406 targets January 2, 2027 and the final demo January 18, 2027, Site 1 is the basement office and hallway (the workshop move is optional), an optional PC #5 executive Grafana viewer was added, and Sprint 5 was drafted with US-506 and US-507. Next: assign PCs #2–#5 from their specs and start runbook Phase 1.
