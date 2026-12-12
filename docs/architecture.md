# Citadel Architecture — 4-PC Purdue Model (Dual-NIC L4 + Air-Gapped OT)

> Keep this file in sync with `/deploy/*.yml` (ports, containers, images). Network detail and firewall policy: [`network.md`](network.md).

## Topology Diagram

```mermaid
flowchart TB
    subgraph CORP["Corporate LAN · 192.168.1.0/24 · Internet"]
        DEV["PC #1 citadel-dev · 192.168.1.177<br/>VS Code + Claude Code · pytest · Git"]
        GH[("GitHub Actions")]
        DEV -- "git push :443" --> GH
    end

    subgraph L4["PC #4 citadel-it · Purdue L4 · Flat HP AiO · dual-NIC"]
        RUN["Actions runner + jump-host<br/>NIC 1 · 192.168.1.244"]
        ING["MQTT → Postgres<br/>Ingestion Worker"]
        TS[("TimescaleDB :5432")]
        GF["Grafana Exec Dashboards :3000"]
        ING --> TS --> GF
    end

    FW{{"Level 3.5 boundary = PC #4 NIC 2 · 10.10.0.30<br/>IP forwarding OFF · host firewall<br/>only MQTT :1883 + SSH :22 → PC #3"}}

    subgraph OT["Air-gapped OT LAN · 10.10.0.0/24 · Netgear R8000 · NO WAN"]
        subgraph L23["PC #3 citadel-hmi · Purdue L2–3 · 34-inch Curved HP AiO · 10.10.0.20"]
            GW["OT Gateway<br/>OPC UA subscription → MQTT"]
            HMI["Citadel Operator HMI :8080<br/>widescreen console (container)<br/>FactoryTalk Optix: optional, later"]
            MQ["Mosquitto MQTT :1883"]
            GW --> MQ
        end
        subgraph L01["PC #2 citadel-plant · Purdue L0–1 · Flat HP AiO · 10.10.0.10"]
            SIM["Citadel Reactor Simulator<br/>power · core temp · He pressure/flow<br/>vault + control room radiation"]
            PLC["Virtual PLC<br/>Modbus TCP :502 · OPC UA :4840"]
            SIM --> PLC
        end
    end

    GH -. "runner long-poll :443 (outbound)" .- RUN
    RUN -- "deploy: SSH :22" --> FW
    FW -- "docker over SSH" --> L23
    L23 -. "SSH ProxyJump :22" .-> L01

    PLC -- "Modbus TCP :502" --> GW
    PLC <-- "OPC UA :4840 · read · setpoint write · fault methods" --> HMI
    MQ -- "MQTT :1883 (PC #4 subscribes)" --> FW --> ING
```

## Node & Port Inventory

| PC | Hostname / IP | Purdue | Compose file | Deployed by | Service | Port | Status |
|----|---------------|--------|--------------|-------------|---------|------|--------|
| #1 Dev & CI | `citadel-dev` · 192.168.1.177 | — | — | — | VS Code, Claude Code, Git | — | Active |
| #2 Citadel Plant | `citadel-plant` · 10.10.0.10 | L0–1 | `docker-compose.plant.yml` | PC #4 → SSH ProxyJump via PC #3 | **citadel-plant** container `plant-virtual-plc`, image `citadel/plant` (`simulators/Dockerfile`, base `python:3.12.16-slim-trixie@sha256:5e2b…`). One process: reactor model (`simulators/citadel_reactor.py`) + Virtual PLC serving Modbus TCP and OPC UA (`opc.tcp://…:4840/citadel/plant`) from one latched scan; map in [`tag-map.md`](tag-map.md). Non-root (uid 10001), read-only rootfs, all capabilities dropped, HEALTHCHECK on both ports, no volumes | 502/tcp → container 5020; 4840/tcp | Containerized (US-204); built + smoke-tested in CI, published to ghcr.io by digest (US-206) |
| #3 Control Room | `citadel-hmi` · 10.10.0.20 | L2–3 | `docker-compose.control-room.yml` | PC #4 → SSH | mosquitto (`citadel/mosquitto` → `ghcr.io/…/citadel-mosquitto`, `BROKER_IMAGE` digest pin; `deploy/mosquitto/Dockerfile`: base `eclipse-mosquitto:2.0.20@sha256:2142…` + baked-in `mosquitto.conf`, no bind mount) | 1883/tcp | Live (US-301); own image since US-406 |
| | | | | | ot-gateway (`ghcr.io/…/citadel-ot-gateway`, `GATEWAY_IMAGE` digest pin; non-root, read-only, heartbeat-file healthcheck) | — (outbound only: PC #2 :4840, local :1883) | Built + smoke-tested in CI (US-304) |
| | | | | | **control-hmi** container `cr-control-hmi`, image `citadel/control-hmi` → `ghcr.io/…/citadel-control-hmi` (`control-room/hmi/Dockerfile`, `HMI_IMAGE` digest pin). Widescreen operator console for the 34-inch display: OPC UA client → PC #2 :4840 (F8) for reads, `POWER_SETPOINT_PCT` writes and `TriggerFault`/`ClearFault` calls; stdlib web server, no login, so local display only (inbound 8080 blocked from the network by `setup-firewall.ps1`). Non-root (uid 10001), read-only rootfs, all capabilities dropped, HEALTHCHECK on `/healthz` | 8080/tcp (local display) | Built + smoke-tested in CI (US-402) |
| | | | | (manual, optional) | FactoryTalk Optix (native Windows), project in [`control-room/optix/`](../control-room/optix/README.md); OPC UA client → PC #2 :4840 (F8) | — | Deferred: Rockwell download portal defect (support ticket open); binding checklist + `hmi_preflight` kept ready as an optional drop-in client |
| #4 Enterprise IT | `citadel-it` · 192.168.1.244 (NIC 1) / 10.10.0.30 (NIC 2) | L4 | `docker-compose.enterprise-it.yml` | PC #4 runner (local) | timescaledb (`2.17.2-pg16@sha256:4e45…`); schema `001_schema.sql` + views `002_views.sql` applied by it-ingestion at startup | 5432/tcp | Live (US-302/303/401) |
| | | | | | grafana (`grafana-oss:11.3.0@sha256:a0f8…`), provisioned from `deploy/grafana/` (TimescaleDB datasource + *Citadel Plant Overview* home dashboard on views `v_readings_wide`, `v_latest_scan`, `v_active_alarms`; telemetry/update checks off) | 3000/tcp | Live with dashboards (US-401) |
| | | | | | it-ingestion (`ghcr.io/…/citadel-it-ingestion`, `INGESTION_IMAGE` digest pin; non-root, read-only, heartbeat-file healthcheck) | — (outbound only: PC #3 :1883, local :5432) | Built + smoke-tested in CI (US-304) |
| #4 Enterprise IT | | — | — | — | GitHub Actions self-hosted runner (`self-hosted, windows, enterprise-it`) | outbound 443 | Planned (US-406) |

## Data Flow

1. **L0–1 (PC #2):** Reactor simulator generates telemetry; Virtual PLC exposes it as Modbus registers and OPC UA nodes.
2. **L2–3 (PC #3):** OT Gateway subscribes to PC #2 over OPC UA and publishes one JSON message per PLC scan to the local Mosquitto broker (`citadel/plant/telemetry`, `citadel/plant/alarms`, retained `citadel/gateway/status`); the containerised operator HMI (`control-hmi`, :8080) is a second, independent OPC UA client of PC #2: it reads every tag, writes the power setpoint and calls the fault methods (L2 ↔ L1 control, separate from the L4 Grafana analytics path). FactoryTalk Optix can be added later as another OPC UA client. Modbus TCP :502 stays for `plant_probe` and legacy polling.
3. **L3.5 (PC #4 NIC 2):** PC #4 initiates the only data connection into OT — an MQTT subscription to `10.10.0.20:1883`. IP forwarding is disabled, so PC #4 never routes between networks; PC #4 ↔ PC #2 is blocked at both ends.
4. **L4 (PC #4):** Ingestion worker writes to TimescaleDB hypertables; Grafana serves dashboards to the corporate LAN on :3000.

### Measured end-to-end latency (US-403, 2026-12-03)

Measured on PC #1 with every service in containers on one Docker host, running the **published, digest-pinned images** (`sha-3ef0918`, pulled anonymously from ghcr.io, started with `--pull never`). The test ran 10 fault cycles: `TriggerFault` over OPC UA, then polling every 20 ms for the `VAULT_FAULT` row in TimescaleDB and for the *Active alarms* panel query through Grafana's API.

| Stage | min | median | max | What sets it |
|-------|-----|--------|-----|--------------|
| Fault trigger → PLC scan (SourceTimestamp) | 0.35 s | 0.73 s | 0.88 s | waits for the next 1 s PLC scan |
| PLC scan → DB commit (`ingested_at - time`) | 0.09 s | 1.08 s | 1.55 s | worker batch window (`BATCH_SECONDS=1`); gateway + MQTT add only milliseconds |
| **Fault trigger → row visible in TimescaleDB** | **0.79 s** | **1.96 s** | **2.37 s** | sum of the two above |
| **Fault trigger → Grafana panel query returns it** | **0.80 s** | **1.96 s** | **2.38 s** | Grafana adds ~10 ms |
| On-screen panel update | | | **≤ 3.4 s** | plus up to the 1 s dashboard refresh |

Steady-state telemetry over 1,183 GOOD rows (about 3 minutes): PLC scan → DB commit p50 1.10 s, p95 1.54 s, max 1.56 s. The latency budget is therefore about **one scan plus one batch window**. Lowering `BATCH_SECONDS` trades insert efficiency for speed. The vault dose rate itself then ramps over about 5 s (`fault_ramp_s`, plant physics, not pipeline delay).

**Store-and-forward observed:** the gateway started about 20 s before the worker in this run. The worker's persistent MQTT session made Mosquitto hold those 19 scans (133 rows) and deliver them on connect, all stored, with none lost or duplicated. Those rows show `ingested_at - time` up to about 22 s and are excluded from the steady-state figures. Cross-PC numbers (two real hops across L3.5) are re-measured in US-406.

## CI/CD Flow

`git push` (PC #1) → GitHub Actions `test` job (GitHub-hosted: ruff lint + format check, mypy --strict, pytest) → on pass, deploy jobs run on the **single self-hosted runner on PC #4**:
- **Enterprise IT:** `deploy/deploy-stack.ps1 -Target EnterpriseIT` pulls by digest and starts the stack locally (no build on PC #4).
- **Plant image:** built from the compose file, smoke-tested (both protocols, non-root, read-only) and, on `main`, pushed as-is to `ghcr.io/<owner>/citadel-plant:sha-<commit>` with the `GITHUB_TOKEN`; the job summary prints the digest-pinned `PLANT_IMAGE` ref.
- **Gateway + ingestion images (US-304):** built in the same job, run as containers in a full pipeline smoke test (plant container → gateway → Mosquitto → worker → TimescaleDB: healthy, uid 10001, ≥ 5 scans of exactly 7 rows, clean-stop flush), then pushed as-is to `ghcr.io/<owner>/citadel-ot-gateway` and `…/citadel-it-ingestion`; the job summary prints `GATEWAY_IMAGE` and `INGESTION_IMAGE` digest refs next to `PLANT_IMAGE`.
- **Operator HMI image (US-402):** built in the same job, run hardened (`--read-only`, `--cap-drop ALL`) against the plant container, smoke-tested over HTTP (healthy, uid 10001, live OPC UA link, setpoint write + `BadOutOfRange`, fault trigger/clear), then pushed to `ghcr.io/<owner>/citadel-control-hmi`; the job summary prints the `HMI_IMAGE` digest ref.
- **Broker image (US-406):** `citadel-mosquitto` is built first and serves as the broker for the gateway and pipeline tests, so the baked-in config is what gets tested; published with the `BROKER_IMAGE` digest ref.
- **Digest hand-off (US-406):** the `test` job passes the five published digest refs to the deploy job as outputs, so a push deploys exactly the images it tested (`deploy/.env` pins are for manual runs only).
- **Plant / Control Room:** `deploy/deploy-stack.ps1` pulls by digest on PC #4, transfers with `docker save` / `docker load` over `ssh://…`, verifies the digest on the target, then runs `docker compose up --pull never --wait` there (Plant reached via ProxyJump through PC #3).

Deploy jobs are gated by repo variable `RUNNERS_READY` until the PC #4 runner is registered (US-406). Details: [`network.md` §6](network.md#6-deployment-path--pc-4-as-jump-host--runner).
