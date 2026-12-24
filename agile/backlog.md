# Citadel Living Backlog — MVP (re-baselined 2026-12-23: hardware live by January 2, final demo January 18, 2027)

**Budget:** ~100 hours part-time ≈ 16–17 h/week. Sprints are one calendar week.
**MVP definition:** A live `git push` from PC #1 tests and deploys to all 3 execution PCs; reactor telemetry flows PC #2 → PC #3 (HMI + MQTT) → L3.5 firewall → PC #4 (TimescaleDB + Grafana).

| Sprint | Dates (2026) | Theme | Detail |
|--------|--------------|-------|--------|
| 1 | Nov 21 – Nov 29 | Foundation, Topology & Pipeline | ✅ Closed Nov 23 — see `sprint-01.md` |
| 2 | Nov 30 – Dec 6 | Citadel Plant Floor: Simulator + Virtual PLC | ✅ Closed Nov 23 — see `sprint-02.md` |
| 3 | Dec 7 – Dec 13 | Control Room Gateway + MQTT → Enterprise Ingestion | below |
| 4 | Dec 3 – Jan 2, 2027 | Operator HMI, Grafana Dashboards & Hardware Rollout | extended for US-406 — see `sprint-04.md` |
| 5 | Jan 3 – Jan 10, 2027 | Verification Drills & Hardening (light: day-job deadline Jan 7) | see `sprint-05.md` |
| 6 | Jan 11 – Jan 18, 2027 | Polish, Live Demo & Portfolio Wrap-up | below |

---

## Sprint 2 — Citadel Plant Floor (PC #2, L0–1) · detail in `sprint-02.md`
- [x] **US-201** Coupled reactor physics (power → core temp → He pressure; flow cooling) + physical radiation zones `VAULT_RAD_USVH` (~1.5, fault 25–80 µSv/h) / `CONTROL_ROOM_RAD_USVH` (~0.20 µSv/h) + fault trigger.
- [x] **US-202** Virtual PLC exposing plant tags over Modbus TCP :502 (register map in `/docs/tag-map.md`).
- [x] **US-203** Same tags over OPC UA :4840 (documented node IDs).
- [x] **US-204** Containerize the Plant Floor (air-gap-ready, non-root image); enable in `docker-compose.plant.yml`.
- [x] **US-205** Protocol integration tests + `plant_probe` CLI (Modbus/OPC UA read-back).
- [x] **US-206** Pin all Docker images by SHA-256 digest.
- [x] **US-207** Lock exact dependency versions (`pytest` and new runtime deps).

## Sprint 3 — Control Room Gateway & Enterprise Ingestion (PC #3 → PC #4)
- [ ] **US-301** OT Gateway on PC #3: poll Modbus from PC #2, publish JSON to MQTT topic hierarchy (`citadel/<area>/<tag>`).
- [ ] **US-302** MQTT topic & payload schema documented (`/docs/mqtt-schema.md`).
- [ ] **US-303** Ingestion worker on PC #4: subscribe across firewall, batch-insert into TimescaleDB hypertable.
- [ ] **US-304** DB schema migration script (hypertable, retention, continuous aggregate for 1-min rollups).
- [ ] **US-305** End-to-end MQTT across L3.5 (PC #4 `10.10.0.30` → PC #3 `10.10.0.20:1883`) working under the `setup-firewall.ps1` baseline; ingestion container confirmed unable to reach PC #2.
- [ ] **US-306** pytest for gateway mapping and ingestion parsing (broker/DB mocked).

## Sprint 4 — Operator HMI & Executive Dashboards
- [ ] **US-401** FactoryTalk Optix project on PC #3 (34" widescreen layout): reactor overview, helium loop, radiation panel, connected via OPC UA.
- [ ] **US-402** Optix project files versioned in repo (`/control-room/optix/`) with export/import notes.
- [ ] **US-403** Grafana provisioned as code (datasource + dashboards JSON in `/deploy/grafana/`): exec KPI view, trends, uptime.
- [ ] **US-404** End-to-end latency check (sim value change → Grafana) documented.
- [ ] **US-406** *(carried from Sprint 1 US-104/US-105; **target January 2, 2027**: hardware provisioned and all 5 `@sha256:` images deployed and verified)* **PC #4 dual-NIC jump-host deployment + live network verification.** PCs #2/#3 are air-gapped and cannot host runners, so PC #4 is the single deploy point (see `docs/network.md` §6):
  - [ ] Apply `deploy/setup-firewall.ps1` on PC #2 (`Plant`), PC #3 (`ControlRoom`), PC #4 (`EnterpriseIT`); `-VerifyOnly` all PASS
  - [ ] Run and record the `docs/network.md` §7 verification matrix (incl. negative checks PC #4 ↛ PC #2, host and in-container)
  - [x] Public repo + self-hosted runner guard: **Settings → Actions → General → "Require approval for all outside collaborators"** enabled for fork PR workflows (2026-11-30); repo stays public by choice, so the `deploy` job must keep skipping `pull_request` events and running only on `main`
  - [ ] Register **one** self-hosted runner on PC #4 (`self-hosted, windows, enterprise-it`) as a Windows service with Docker access
  - [ ] OpenSSH Server on PC #2/#3 (key-only auth, `citadel` user); runner's `~/.ssh/config` with `ProxyJump citadel-hmi` for `citadel-plant`
  - [x] Decide Docker on PC #2/#3: Docker Desktop + auto-login (PM, 2026-12-12), not Docker Engine in WSL
  - [ ] Decide time sync for the air-gapped PCs (no NTP flow in the matrix; telemetry carries PC #2's clock)
  - [x] Bake `mosquitto.conf` into a custom image (no bind mounts for remotely deployed services): `deploy/mosquitto/Dockerfile`, `BROKER_IMAGE`
  - [x] Rework `deploy.yml` matrix: all jobs `runs-on` PC #4; digests handed over from the `test` job → `deploy/deploy-stack.ps1` (pull by digest, save/load, digest check on target, `compose up --pull never --wait`). Rehearsed on PC #1 against an isolated Docker daemon over TCP; the SSH/ProxyJump leg is still to be proven on the real PCs
  - [x] Make the new `citadel-mosquitto` ghcr.io package public after its first publish (the runner pulls without a login), then pin `BROKER_IMAGE` in `deploy/.env.example`
  - [ ] Confirm the containerd image store on PCs #2/#3 (`docker info`, network.md §6)
  - [ ] Configure secrets (`POSTGRES_PASSWORD`, `GRAFANA_ADMIN_PASSWORD`) and variables (`PLANT_HOST=10.10.0.10`, `CONTROL_ROOM_HOST=10.10.0.20`); set `RUNNERS_READY=true`
  - [ ] Verify one `git push` deploys all 3 stacks; `docker compose ps` healthy on PC #3 and PC #4
  - [ ] Evidence: run the probe from PC #3 (PASS, same scan) and record the table here. PC #3 has no pip, but the probe ships in the plant image: load `$PLANT_IMAGE` on PC #3 too, then `docker run --rm --pull never $PLANT_IMAGE python -m simulators.plant_probe --host 10.10.0.10` (uses flows F7/F8)

## Sprint 5 — Alarms, Scenarios & Hardening
- [ ] **US-501** Alarm limits (HI/HIHI/LO/LOLO) in PLC + HMI alarm banner + Grafana alert rules.
- [ ] **US-502** Scenario injector: "helium leak", "loss of flow" triggerable from CLI/HMI (vault radiation spike delivered early in US-201).
- [ ] **US-503** Mosquitto auth (password file), OPC UA `Basic256Sha256` Sign&Encrypt with certificates, non-default DB/Grafana credentials via secrets.
- [ ] **US-504** Container healthchecks + `restart: unless-stopped` verified across reboot of each PC.
- [ ] **US-506** Level 3.5 backpressure and zero-loss replay drill (detail in `sprint-05.md`).
- [ ] **US-507** Campaign traceability: `test_campaigns` table with the five image digests, plus a CLI exporter (detail in `sprint-05.md`).
- [x] **US-505** Pipeline: add lint (ruff) + type check (mypy) gates ("no tests" tolerance already removed in Sprint 1). *Pulled forward 2026-11-30:* `ruff check` + `ruff format --check` + `mypy --strict` (asyncua treated as untyped at the boundary) run before pytest in CI; `ruff==0.17.5`, `mypy==2.4.1`, lock regenerated (`librt` held at 0.16.0 by the 2-week rule).

## Sprint 6 — Polish & Live Demo (final demo and portfolio wrap-up: January 18, 2027)
- [ ] **US-601** Demo script (`/docs/demo-script.md`): live `git push` on PC #1 shown as CI/CD kickoff screen → Actions run → visible change on PC #2, PC #3 HMI, and PC #4 Grafana; timed run-of-show with fallback steps.
- [ ] **US-602** Full dress rehearsal across all 4 PCs; issues logged and fixed.
- [ ] **US-603** README + architecture final pass; screenshots/GIFs of each screen.
- [ ] **US-604** *(Optional)* Citadel enclosure graphics / signage for the 3 HP All-in-Ones (Plant Floor, Control Room, Enterprise IT).
- [ ] **US-605** Portfolio write-up and 3–5 min recorded demo video.

---

## Icebox (post-MVP)
- OPC UA → MQTT Sparkplug B
- Replace dual-homed PC #4 with a true L3.5 DMZ (firewall pair or data diode + DMZ broker)
- VLAN-segment the flat OT /24 (separate L1 and L2–3 broadcast domains)
- Historian replay & anomaly detection on TimescaleDB
