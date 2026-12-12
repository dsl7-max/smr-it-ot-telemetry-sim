# Operator Cheat Sheet (PC #1 local lab)

Everyday commands for running the full Citadel chain on PC #1:
plant → ot-gateway → Mosquitto → it-ingestion → TimescaleDB → Grafana,
plus the operator HMI (plant ↔ control-hmi over OPC UA).
Run them from the repo root in PowerShell.

Setting up the workshop PCs (#2, #3, #4)? Follow the [workshop provisioning runbook](workshop-provisioning-runbook.md).

## One-time setup

```powershell
Copy-Item deploy\.env.example deploy\.env   # gitignored; then edit it:
#   PLANT_HOST=host.docker.internal
#   CONTROL_ROOM_HOST=host.docker.internal
#   replace every change-me password
#   comment out the *_IMAGE lines to build locally (needed while the ghcr.io packages are private)
```

## Start all 3 stacks

```powershell
docker compose --env-file deploy\.env -f deploy\docker-compose.plant.yml up -d
docker compose --env-file deploy\.env -f deploy\docker-compose.control-room.yml up -d
docker compose --env-file deploy\.env -f deploy\docker-compose.enterprise-it.yml up -d
docker ps --format "table {{.Names}}\t{{.Status}}"   # all seven should say (healthy)
```

Add `--build` after `up -d` after changing code, so the images are rebuilt.

## Run the published images instead (no local build)

Keep the `*_IMAGE` pins in `deploy\.env` (the ghcr.io packages are public, no login needed), then:

```powershell
docker compose --env-file deploy\.env -f deploy\docker-compose.plant.yml up -d --no-build
docker compose --env-file deploy\.env -f deploy\docker-compose.control-room.yml up -d --no-build
docker compose --env-file deploy\.env -f deploy\docker-compose.enterprise-it.yml up -d --no-build
```

Start enterprise-it first if you don't want the worker to catch up on queued scans (it will anyway, nothing is lost).

## Deploy by digest (PC #4 jump-host)

CI runs this on every push to `main`. By hand, it uses the `*_IMAGE` pins in `deploy\.env` (all must be set, including `BROKER_IMAGE`):

```powershell
.\deploy\deploy-stack.ps1 -Target Plant -DryRun   # show the images and the target, change nothing
.\deploy\deploy-stack.ps1 -Target Plant           # then ControlRoom, then EnterpriseIT
```

## Operator HMI (PC #3 console)

Open **http://localhost:8080** to see the live gauges, both shielding layers and the controls:
the power setpoint (APPLY), **TRIGGER VAULT FAULT** (asks you to confirm) and **CLEAR FAULT**. The controls act on the PLC directly over OPC UA.
On the workshop PC #3, use the same URL (or `http://10.10.0.20:8080` on that PC). Other PCs cannot reach it.

```powershell
docker compose --env-file deploy\.env -f deploy\docker-compose.control-room.yml up -d --build control-hmi  # rebuild just the HMI
docker logs cr-control-hmi --tail 20                                       # operator actions are logged here
$env:PYTHONPATH='control-room\hmi'; $env:PLANT_HOST='localhost'; .venv\Scripts\python.exe -m citadel_hmi  # from source (stop cr-control-hmi first)
```

## Dashboard

Open **http://localhost:3000** and log in as `admin` with `GRAFANA_ADMIN_PASSWORD` from `deploy\.env`.
The *Citadel Plant Overview* is the home page and refreshes every second.

## Probe & fault injection

```powershell
.venv\Scripts\python.exe -m simulators.plant_probe --host localhost                 # read-only, both protocols
.venv\Scripts\python.exe -m simulators.plant_probe --host localhost --trigger-fault # vault radiation spike
.venv\Scripts\python.exe -m simulators.plant_probe --host localhost --clear-fault
.venv\Scripts\python.exe -m simulators.hmi_preflight --host localhost                  # Optix contract check (before opening Optix)
.venv\Scripts\python.exe -m simulators.hmi_preflight --host localhost --exercise-fault # + call TriggerFault / ClearFault
```

## Stop all 3 stacks cleanly

```powershell
docker compose -p citadel-enterprise-it down
docker compose -p citadel-control-room down
docker compose -p citadel-plant down
```

Stopping by project name (`-p`) needs no `.env`. Data persists in Docker volumes; add `-v` to the
enterprise-it `down` for a clean database and Grafana.
