powershell

# --- START ALL 3 STACKS LOCALLY ON PC #1 ---
docker compose --env-file deploy\.env -f deploy\docker-compose.plant.yml up -d
docker compose --env-file deploy\.env -f deploy\docker-compose.control-room.yml up -d
docker compose --env-file deploy\.env -f deploy\docker-compose.enterprise-it.yml up -d

# --- PROBE & FAULT INJECTION ---
.venv\Scripts\python.exe -m simulators.plant_probe --host localhost
.venv\Scripts\python.exe -m simulators.plant_probe --host localhost --trigger-fault
.venv\Scripts\python.exe -m simulators.plant_probe --host localhost --clear-fault

# --- STOP ALL 3 STACKS CLEANLY ---
docker compose -p citadel-enterprise-it down
docker compose -p citadel-control-room down
docker compose -p citadel-plant down
