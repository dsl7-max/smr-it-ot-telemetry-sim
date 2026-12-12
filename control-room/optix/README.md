# Citadel Operator HMI — FactoryTalk Optix (PC #3, US-402)

Widescreen operator HMI for the 34" curved display on PC #3 `citadel-hmi` (Purdue L2–3). It runs **natively on Windows** (not in a container) and talks straight to the Virtual PLC on PC #2 over OPC UA (flow F8 in [`docs/network.md`](../../docs/network.md)). The tag contract it binds to is [`docs/tag-map.md`](../../docs/tag-map.md); the binding table below is test-enforced against the code (`simulators/virtual_plc/tests/test_optix_bindings.py`).

Status: **deferred, optional.** Rockwell's download portal has a server-side sign-in defect (support ticket open), so the operator HMI ships as the containerised console in [`control-room/hmi/`](../hmi/README.md) (US-402). Optix can be added later as a second OPC UA client: this guide, the test-enforced binding checklist and `simulators/hmi_preflight.py` are kept ready for it.

## 1. Install (next session)

1. Download the latest **FactoryTalk Optix Studio** for Windows from Rockwell Automation (free Studio license; runtime/deploy limits depend on the license, see Sprint 4 risks).
2. Record the exact version here when installed: `Optix Studio ____________`.
3. Create a new project **`CitadelHMI`** in this folder (`control-room/optix/CitadelHMI/`), target: Windows / local runtime, resolution **3440 × 1440** (34" ultrawide; adjust to the panel's native resolution).

## 2. OPC UA connection

In Optix Studio: **Communication → New → OPC UA client**, then set:

| Setting | Local testing (PC #1) | Workshop (PC #3 → PC #2) |
|---------|-----------------------|--------------------------|
| Server endpoint URL | `opc.tcp://localhost:4840/citadel/plant` | `opc.tcp://10.10.0.10:4840/citadel/plant` |
| Security policy / mode | `None` / `None` | `None` / `None` (US-503 moves to `Basic256Sha256` Sign & Encrypt) |
| Authentication | Anonymous | Anonymous |
| Namespace | URI `urn:citadel:plant` (index 2; bind by URI where Optix offers it) | same |

- **Local:** start the plant first (`docker compose --env-file deploy\.env -f deploy\docker-compose.plant.yml up -d`, see the [operator cheat sheet](../../docs/operator-cheat-sheet.md)), then **Browse** the server in Optix to import the nodes.
- **Workshop:** PC #2's firewall only admits PC #3 (10.10.0.20) on :4840, so connect from PC #3 itself. Check reachability first: `Test-NetConnection 10.10.0.10 -Port 4840`.
- **Preflight first:** before importing nodes, prove the server side of the contract from the same machine:
  `python -m simulators.hmi_preflight --host localhost` (PC #1, from `.venv`) or, on PC #3 (no pip, the tool ships in the plant image):
  `docker run --rm --pull never $PLANT_IMAGE python -m simulators.hmi_preflight --host 10.10.0.10`.
  It resolves every checklist row by browse path, checks data type and write access, writes the setpoint back and confirms an out-of-range write is answered with `BadOutOfRange`, watches the heartbeat move inside the 3 s comms window, and (with `--exercise-fault`) calls both methods. **PASS here + a binding failure in Optix = fix the Optix project, not the PLC.**
- Keep the endpoint in **one** place (the OPC UA client object) so switching local ↔ workshop is a single edit. Never hard-code the IP inside screens or scripts.

## 3. Tag and method binding checklist

Import the server's address space (Browse → select `Objects/Citadel` → import), then bind:

| Done | Optix widget | OPC UA node (`ns=2;s=…`) | Browse path | Type | Access | Display |
|------|--------------|--------------------------|-------------|------|--------|---------|
| [ ] | Gauge "Reactor power" | `REACTOR_POWER_PCT` | Citadel/Reactor | Double | R | 0–120 %, nominal 100 |
| [ ] | Gauge "Core outlet temp" | `CORE_TEMP_C` | Citadel/Reactor | Double | R | 0–1500 °C, nominal 750 |
| [ ] | Gauge "He loop pressure" | `HE_LOOP_PRESS_BAR` | Citadel/Reactor | Double | R | 0–100 bar, nominal 70 |
| [ ] | Gauge "He mass flow" | `HE_FLOW_KGS` | Citadel/Reactor | Double | R | 0–120 kg/s, nominal 90 |
| [ ] | Spinbox/slider "Power setpoint" | `POWER_SETPOINT_PCT` | Citadel/Reactor | Double | **R/W** | 0–100 %; out of range → `BadOutOfRange` (show it) |
| [ ] | Gauge/trend "Vault dose rate" | `VAULT_RAD_USVH` | Citadel/Radiation/Vault | Double | R | 0–100 µSv/h, log trend; normal ~1.5, fault 25–80 |
| [ ] | Lamp "Vault fault active" | `FAULT_TRIGGER` | Citadel/Radiation/Vault | Boolean | R | red when true (read-only: command via methods) |
| [ ] | Gauge "Control room dose rate" | `CONTROL_ROOM_RAD_USVH` | Citadel/Radiation/ControlRoom | Double | R | 0–10 µSv/h, normal ~0.20 |
| [ ] | Label + "comms OK" lamp | `PLC_HEARTBEAT_COUNT` | Citadel/PLC | Int32 | R | scan counter; lamp red if unchanged for 3 s |

| Done | Optix widget | OPC UA method | On object | Arguments |
|------|--------------|---------------|-----------|-----------|
| [ ] | Button "TRIGGER FAULT" (confirm dialog) | `TriggerFault` | Citadel/Radiation/Vault | none |
| [ ] | Button "CLEAR FAULT" | `ClearFault` | Citadel/Radiation/Vault | none |

Acceptance check (US-402): with the dashboard open in Grafana, press **TRIGGER FAULT** in Optix → vault lamp red, vault gauge climbs to 25–80 µSv/h, control-room gauge stays flat, and the Grafana *Active alarms* panel shows `VAULT_FAULT` within ~3 s. **CLEAR FAULT** reverses it. Change the setpoint to 50 % → power and core temperature ramp down on both HMI and Grafana.

## 4. Git: what to commit

Optix projects are mostly text (YAML node files), so they diff and review well. Commit:

- `CitadelHMI/CitadelHMI.optix` (project file)
- `CitadelHMI/Nodes/**` (screens, objects, OPC UA client config, as YAML)
- `CitadelHMI/ProjectFiles/**` (images, NetLogic C# sources) **except** build output

Never commit (covered by [`.gitignore`](.gitignore)): build output (`bin/`, `obj/`), IDE state (`.vs/`, `*.user`), runtime/emulator data, logs, and anything holding **certificates or private keys** (OPC UA PKI stores, `*.pfx`, `*.der`, `*.pem`). Re-check `git status` after the first save and extend the ignore file if Studio creates other generated folders.

**Export / import:** to move the project to PC #3 (air-gapped, no Git there), use Optix Studio's export (or zip `CitadelHMI/`) on PC #1, carry it to PC #3 with the deploy media, and open it there. The repo stays the source of truth: changes made on PC #3 come back the same way and are committed from PC #1.
