# Citadel Operator HMI (PC #3, Purdue L2, US-402)

A widescreen operator console for the 34" curved display on PC #3 `citadel-hmi`. It is an **OPC UA client of the Virtual PLC** on PC #2 (flow F8, `opc.tcp://${PLANT_HOST}:4840/citadel/plant`). It reads every tag, writes `POWER_SETPOINT_PCT` and calls `TriggerFault` / `ClearFault`. This is L2 ↔ L1 control, separate from the L4 Grafana analytics on PC #4.

```
browser (PC #3 display) --HTTP :8080--> control-hmi container --OPC UA :4840--> Virtual PLC (PC #2)
```

## What the operator sees

- **Header:** PLC link lamp (green = heartbeat moving, amber = connected but the heartbeat has stalled for 3 s, red = disconnected), the endpoint, the heartbeat counter and the clock.
- **Alarm banner:** flashes red for `VAULT RADIATION FAULT`. It turns amber for `PLC COMMS LOST`, when the values on screen are frozen and greyed out.
- **Reactor & helium loop:** gauges for `REACTOR_POWER_PCT`, `CORE_TEMP_C`, `HE_LOOP_PRESS_BAR` and `HE_FLOW_KGS`, each with its instrument span and a nominal tick.
- **Two-layer radiation shielding:** `VAULT_RAD_USVH` (layer 1) and `CONTROL_ROOM_RAD_USVH` (layer 2) side by side, with log bars, 60 s trends and the vault ÷ control-room shielding factor.
- **Operator controls:** the setpoint slider or number field with **APPLY**, **TRIGGER VAULT FAULT** (asks for confirmation) and **CLEAR FAULT**. The PLC's answer is shown as-is: a setpoint of 120 % comes back as `BadOutOfRange`, because the PLC enforces the range, not the HMI.

## Run

| Where | How |
|-------|-----|
| PC #1 lab | `docker compose --env-file deploy\.env -f deploy\docker-compose.control-room.yml up -d --build control-hmi` (needs `PLANT_HOST=host.docker.internal`), then open http://localhost:8080 |
| From source | `$env:PYTHONPATH='control-room\hmi'; $env:PLANT_HOST='localhost'; .venv\Scripts\python.exe -m citadel_hmi` |
| PC #3 workshop | deployed by the PC #4 jump-host with the `HMI_IMAGE` digest pin (US-406); open http://localhost:8080 on PC #3 |

Environment variables (all optional): `PLANT_HOST`, `PLC_OPCUA_PORT` (4840), `HMI_BIND_HOST` (127.0.0.1; the image sets 0.0.0.0), `HMI_PORT` (8080), `HMI_POLL_SECONDS` (0.5), `HMI_COMMS_WINDOW_S` (3.0) and `OPCUA_TIMEOUT_S` (4.0).

## Security posture (MVP)

- There is **no login**, so the console is for PC #3's own display only. `setup-firewall.ps1 -Role ControlRoom` blocks inbound 8080 from the OT subnet (X6 in `docs/network.md`). Operator accounts come with US-503.
- Operator actions need `Content-Type: application/json`, and any `Origin` header must match the host. Another web page therefore cannot press the buttons (CSRF).
- The page runs under a strict CSP (`default-src 'self'`, no framing) and loads no outside fonts or scripts, so it works in the air gap.
- The container runs as uid 10001 with a read-only rootfs, all capabilities dropped and `no-new-privileges`. It writes nothing at runtime.
- The web server is a deliberately small stdlib asyncio server: one request per connection, an 8 KiB header and 1 KiB body cap, and read timeouts. The image has no web framework and no new dependencies; `asyncua` is already locked.

## Layout

```
citadel_hmi/
  model.py        pure state: comms supervision, alarms, shielding factor, JSON view, setpoint parsing
  plc_link.py     OPC UA session (browse-path binding), poll loop with reconnect, operator commands
  http_server.py  minimal HTTP/1.1 server (limits, security headers)
  app.py          routes: / · /api/state · /api/setpoint · /api/fault/{trigger,clear} · /healthz
  healthcheck.py  container HEALTHCHECK (GET /healthz)
  static/         index.html, hmi.css, hmi.js (no libraries)
  tests/          unit, HTTP, loopback against an in-process PLC, container smoke (HMI_SMOKE_URL)
```

FactoryTalk Optix is an optional, later OPC UA client of the same PLC: see [`../optix/README.md`](../optix/README.md).
