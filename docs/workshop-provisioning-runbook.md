# Workshop Provisioning Runbook (US-406)

Takes PCs #2, #3 and #4 from "powered off for years" to a live `git push` deploy. Work top to bottom: **each phase ends with a gate, and you don't start the next phase until the gate passes.**

Addresses, flows and firewall rules: [`network.md`](network.md). Everyday commands: [`operator-cheat-sheet.md`](operator-cheat-sheet.md).

| PC | Hostname | Phase 1 address | Final address | Internet after Phase 2 |
|----|----------|-----------------|---------------|------------------------|
| #2 | `citadel-plant` | home Wi-Fi, DHCP | Ethernet `10.10.0.10` | **None** |
| #3 | `citadel-hmi` | home Wi-Fi, DHCP | Ethernet `10.10.0.20` | **None** |
| #4 | `citadel-it` | home Wi-Fi `192.168.1.244` | Wi-Fi `192.168.1.244` + Ethernet `10.10.0.30` | Yes, Wi-Fi only |

## Site layout

The rig is built in two places. These are **sites**, not phases: Phases 1–4 below all happen at Site 1.

- **Site 1 (now): basement office and hallway.**
  - Basement office: PC #1 (dev) at the desk, and PC #4 (dual-NIC Enterprise IT and jump-host) in the closet nook.
  - Adjacent hallway: PC #2 (Plant Floor) and PC #3 (34-inch curved Control Room HMI), behind the offline Netgear R8000 (`10.10.0.0/24`).
  - PC #4's OT Ethernet port needs a cable run from the closet nook to the R8000 in the hallway. Its Wi-Fi must reach the home router from the closet, so check the signal there before Phase 1.
- **Site 2 (optional, later): detached workshop.** Move the rig only after Gate 4 passes and the lab has run cleanly for a while. Addresses, firewall rules and SSH settings don't change. After the move, repeat Phase 3's `-VerifyOnly` checks, 4.5's smoke test and the reboot test.
- **PC #5 (optional): executive Grafana viewer.** A browser-only PC on the home LAN; see [PC #5](#pc-5-optional-executive-grafana-viewer) at the end.

**Two Windows accounts per PC.** Commands marked **[admin]** go in an elevated PowerShell (Run as Administrator). Commands marked **[citadel]** go in a normal PowerShell while signed in as `citadel`, the local *standard* user that runs Docker Desktop, receives SSH deploys and, on PC #4, runs the Actions runner.

---

## Phase 1: Temporary Online Prep (home Wi-Fi, all three PCs)

Everything that needs the Internet happens here. After Phase 2, PCs #2 and #3 can't download anything.

### 1.1 Windows version and updates (PCs #2, #3, #4)

- [ ] Connect to home Wi-Fi. Run `winver` and note the edition, version and build in the [evidence table](#evidence).
- [ ] Run Settings → Windows Update → Check for updates, reboot, and **repeat until nothing is offered**. Expect several rounds after 2–4 years.
- [ ] Check the final build:

| Result | Verdict |
|--------|---------|
| Windows 11, build **22631 or higher** | OK for Docker Desktop. Prefer version 25H2 or newer: 24H2 and older no longer get security updates (Home/Pro) |
| Windows 10 22H2, build **19045** | Meets Docker Desktop's minimum, but Windows 10 support ended in October 2025. Acceptable on air-gapped PCs #2/#3; upgrade **PC #4** to Windows 11 if its hardware allows, because it stays on the Internet |
| Anything lower | Stop: update or upgrade first |

- [ ] Check the hardware: at least 8 GB RAM, and Task Manager → Performance → CPU shows **Virtualization: Enabled** (otherwise enable it in the BIOS/UEFI).

> Docker's requirements page lists only Pro, Enterprise and Education editions. PC #1 runs the full chain on Windows 11 Home, so Home works in practice, but it is not on Docker's list.

### 1.2 Hostname, clock, power and account (PCs #2, #3, #4)

- [ ] **[admin]** Set the hostname (use the right name on each PC), keep the PC awake, and sync the clock:

```powershell
Rename-Computer -NewName 'citadel-plant'     # PC #3: citadel-hmi    PC #4: citadel-it
powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0
Set-Service -Name w32time -StartupType Automatic
Start-Service -Name w32time
w32tm /resync
```

- [ ] If the clock was badly wrong at first boot, replace the CMOS battery now. Telemetry is stamped by PC #2's clock, and nothing corrects it after the air gap.
- [ ] **[admin]** Create the `citadel` standard user (a local account, not a Microsoft account):

```powershell
$pw = Read-Host -AsSecureString 'Password for citadel'
New-LocalUser -Name 'citadel' -Password $pw -PasswordNeverExpires
Add-LocalGroupMember -SID 'S-1-5-32-545' -Member 'citadel'   # built-in Users group
Restart-Computer
```

- [ ] Sign in once as `citadel` so Windows creates its profile. **Do not add it to Administrators:** Windows OpenSSH ignores `~\.ssh\authorized_keys` for administrators.

### 1.3 WSL 2 and Docker Desktop (PCs #2, #3, #4)

- [ ] **[admin]** Install WSL without a Linux distribution, then reboot:

```powershell
wsl --install --no-distribution
Restart-Computer
```

- [ ] **[admin]** Update WSL (2.1.5 or later is required) and install Docker Desktop for all users. `--accept-license` accepts the Docker Subscription Service Agreement, so read it first:

```powershell
wsl --update
wsl --version
$installer = "$env:TEMP\DockerDesktopInstaller.exe"
$ProgressPreference = 'SilentlyContinue'     # much faster download in PowerShell 5.1
Invoke-WebRequest -UseBasicParsing 'https://desktop.docker.com/win/main/amd64/Docker%20Desktop%20Installer.exe' -OutFile $installer
Start-Process $installer -Wait -ArgumentList 'install','--quiet','--accept-license','--backend=wsl-2','--no-windows-containers','--always-run-service'
Add-LocalGroupMember -Group 'docker-users' -Member 'citadel' -ErrorAction SilentlyContinue
Restart-Computer
```

- [ ] **[citadel]** Start Docker Desktop and **skip** the sign-in and survey screens. No Docker Hub account is needed. If Windows Firewall asks, choose **Allow**: Cancel creates a Block rule that overrides ours.
- [ ] In Docker Desktop → Settings:
  - General → **Start Docker Desktop when you sign in to your computer**: on
  - General → **Use containerd for pulling and storing images**: on. Without it, digests are lost when images are loaded and `deploy-stack.ps1` stops
  - Updates → **Automatically check for updates**: off on PCs #2 and #3
- [ ] Set up automatic sign-in for `citadel` with [Sysinternals Autologon](https://learn.microsoft.com/en-us/sysinternals/downloads/autologon). Docker Desktop's engine only runs while that user is signed in. *Trade-off: anyone at the PC gets that desktop, which is acceptable in this lab only.*
- [ ] Reboot, touch nothing, wait about two minutes, then **[citadel]**:

```powershell
docker version --format '{{.Server.Version}}'
docker info --format '{{.DriverStatus}}'     # must mention containerd.snapshotter
docker run --rm hello-world
```

### 1.4 OpenSSH Server (PCs #2 and #3 only)

PC #4 only makes SSH connections, so it needs the client (included in Windows), not the server. Nothing may connect into PC #4 from OT.

- [ ] **[admin]** Install it after Docker Desktop, so that SSH sessions find `docker`:

```powershell
Add-WindowsCapability -Online -Name 'OpenSSH.Server~~~~0.0.1.0'
Set-Service -Name sshd -StartupType Automatic
Start-Service sshd
Get-Service sshd | Select-Object Name, Status, StartType
Get-NetIPAddress -AddressFamily IPv4 | Select-Object InterfaceAlias, IPAddress     # note the Wi-Fi address
```

- [ ] If the Wi-Fi network is marked Public, switch it to **Private** for this phase, or SSH may be blocked.

### 1.5 SSH keys for the bastion hop (PC #4 → PC #3 → PC #2)

- [ ] **[citadel] on PC #4:** create the deploy key. It has no passphrase because the runner is unattended, so it must never leave this PC:

```powershell
New-Item -ItemType Directory -Force "$HOME\.ssh" | Out-Null
ssh-keygen -t ed25519 -f "$HOME\.ssh\citadel_deploy_ed25519" -N '""' -C 'citadel-deploy'
notepad "$HOME\.ssh\config."     # the trailing dot stops Notepad adding .txt
```

- [ ] Paste this into the file. **For now, put the two Wi-Fi addresses from 1.4 in `HostName`**; Phase 2 switches them:

```
Host citadel-hmi
    HostName 10.10.0.20
    HostKeyAlias citadel-hmi
    User citadel
    IdentityFile ~/.ssh/citadel_deploy_ed25519
Host citadel-plant
    HostName 10.10.0.10
    HostKeyAlias citadel-plant
    User citadel
    IdentityFile ~/.ssh/citadel_deploy_ed25519
    ProxyJump citadel-hmi
```

`HostKeyAlias` files each PC's host key under its name, so the trust you confirm now survives the address change. Without it the runner would fail later with "Host key verification failed".

- [ ] **[citadel] on PC #4:** copy the *public* key across, using the `citadel` password. Compare each fingerprint with the one shown on the target by `ssh-keygen -lf C:\ProgramData\ssh\ssh_host_ed25519_key.pub` before typing `yes`:

```powershell
scp "$HOME\.ssh\citadel_deploy_ed25519.pub" citadel-hmi:citadel_deploy.pub
scp "$HOME\.ssh\citadel_deploy_ed25519.pub" citadel-plant:citadel_deploy.pub
```

- [ ] **[citadel] on PC #3, then on PC #2:**

```powershell
New-Item -ItemType Directory -Force "$HOME\.ssh" | Out-Null
Get-Content "$HOME\citadel_deploy.pub" | Add-Content -Encoding ascii "$HOME\.ssh\authorized_keys"
Remove-Item "$HOME\citadel_deploy.pub"
```

- [ ] **[citadel] on PC #4:** both must print the hostname **without asking for a password**, and Docker must answer over SSH:

```powershell
ssh -o BatchMode=yes citadel-hmi hostname
ssh -o BatchMode=yes citadel-plant hostname
docker -H ssh://citadel-hmi   version --format '{{.Server.Version}}'
docker -H ssh://citadel-plant version --format '{{.Server.Version}}'
```

- [ ] **[admin] on PCs #2 and #3:** once key login works, turn password login off:

```powershell
$cfg = "$env:ProgramData\ssh\sshd_config"
(Get-Content $cfg) -replace '^#?\s*PasswordAuthentication\s.*', 'PasswordAuthentication no' | Set-Content -Encoding ascii $cfg
Restart-Service sshd
& "$env:WINDIR\System32\OpenSSH\sshd.exe" -T | Select-String '^passwordauthentication'     # must say: no
```

- [ ] **[citadel] on PC #4:** repeat the two `ssh -o BatchMode=yes` checks.

### 1.6 Files to download while online

- [ ] **[admin] on PCs #2 and #3:** fetch the firewall script. This is provisioning only: application code still arrives solely through the pipeline.

```powershell
New-Item -ItemType Directory -Force 'C:\citadel' | Out-Null
Invoke-WebRequest -UseBasicParsing 'https://raw.githubusercontent.com/dsl7-max/smr-it-ot-telemetry-sim/main/deploy/setup-firewall.ps1' -OutFile 'C:\citadel\setup-firewall.ps1'
```

- [ ] **[admin] on PC #4:** install Git and allow local scripts. GitHub's `powershell` steps don't bypass the Windows default policy, which would block every deploy:

```powershell
winget install --id Git.Git -e
Set-ExecutionPolicy -Scope LocalMachine -ExecutionPolicy RemoteSigned
```

- [ ] **[citadel] on PC #4**, in a new window: `git clone https://github.com/dsl7-max/smr-it-ot-telemetry-sim.git "$HOME\citadel"`

**Gate 1:** all three PCs fully updated with Docker running after an untouched reboot; key-only SSH works from PC #4 to PC #3 and through it to PC #2; the firewall script is on PCs #2 and #3.

---

## Phase 2: Netgear R8000 Air-Gapped Cutover (`10.10.0.0/24`)

### 2.1 Router (from PC #3, Wi-Fi off, by cable)

The router's factory address is usually `192.168.1.1`, the same as the home router. Configure it from a PC that is **not** on home Wi-Fi at the time.

- [ ] **Unplug anything from the Internet (WAN) port and leave it empty for good.** Put a label over it.
- [ ] Cable PC #3 to a LAN port and open `http://routerlogin.net` (or `http://192.168.1.1`). If the admin password is lost, factory-reset the router.
- [ ] Change the admin password. Turn off remote management and UPnP.
- [ ] Advanced → Setup → LAN Setup: router address `10.10.0.1`, mask `255.255.255.0`, DHCP range `10.10.0.100`–`10.10.0.199`. The router restarts; reconnect at `http://10.10.0.1`.
- [ ] Same page, Address Reservation: `10.10.0.10` for PC #2, `10.10.0.20` for PC #3 and `10.10.0.30` for PC #4, using each PC's **Ethernet** MAC address (`Get-NetAdapter`).
- [ ] Turn off **all three** Wi-Fi radios (one 2.4 GHz, two 5 GHz) and any guest networks. Confirm with a phone that the network names are gone.

> **Reservations are the backup; static addresses are the rule.** PC #4 must be static, because DHCP would give its OT port a default gateway, and `setup-firewall.ps1` reports that as a FAIL. Static addresses on PCs #2/#3 also keep the plant running if the router loses its settings. If the firmware refuses reservations outside the DHCP range, skip them.

### 2.2 PCs #2 and #3: cable in, Wi-Fi gone for good

- [ ] Compare the clock with a phone first, and run `w32tm /resync` one last time. This is the final automatic time sync.
- [ ] Cable the PC to an R8000 LAN port, then **[admin]** (check the adapter names with `Get-NetAdapter` first; on PC #3 use `10.10.0.20`):

```powershell
Set-NetIPInterface -InterfaceAlias 'Ethernet' -AddressFamily IPv4 -Dhcp Disabled
Remove-NetIPAddress -InterfaceAlias 'Ethernet' -AddressFamily IPv4 -Confirm:$false -ErrorAction SilentlyContinue
New-NetIPAddress -InterfaceAlias 'Ethernet' -IPAddress '10.10.0.10' -PrefixLength 24     # no gateway needed
netsh wlan delete profile name=*                                                        # forget every Wi-Fi network
Disable-NetAdapter -Name 'Wi-Fi' -Confirm:$false
```

- [ ] Prove the air gap. This must say **False**:

```powershell
(Test-NetConnection github.com -Port 443).TcpTestSucceeded
```

### 2.3 PC #4: dual-homed

- [ ] **Wi-Fi (NIC 1):** reserve `192.168.1.244` for it on the *home* router, and turn off "Random hardware addresses" for that network or the reservation won't match. Also reserve `192.168.1.177` for PC #1.
- [ ] **Ethernet (NIC 2):** cable it to the R8000, then **[admin]**. There is deliberately **no** `-DefaultGateway` and no DNS:

```powershell
Set-NetIPInterface -InterfaceAlias 'Ethernet' -AddressFamily IPv4 -Dhcp Disabled
Remove-NetIPAddress -InterfaceAlias 'Ethernet' -AddressFamily IPv4 -Confirm:$false -ErrorAction SilentlyContinue
Remove-NetRoute -InterfaceAlias 'Ethernet' -DestinationPrefix '0.0.0.0/0' -Confirm:$false -ErrorAction SilentlyContinue
New-NetIPAddress -InterfaceAlias 'Ethernet' -IPAddress '10.10.0.30' -PrefixLength 24
Get-NetIPAddress -AddressFamily IPv4 | Where-Object IPAddress -in '192.168.1.244','10.10.0.30'     # two rows
Get-NetRoute -DestinationPrefix '0.0.0.0/0' | Select-Object InterfaceAlias, NextHop                # Wi-Fi only
```

- [ ] **[citadel]** Change the two `HostName` lines in `~\.ssh\config` to `10.10.0.20` and `10.10.0.10`, then repeat the checks (no password, no host key question):

```powershell
ssh -o BatchMode=yes citadel-hmi hostname
ssh -o BatchMode=yes citadel-plant hostname
(Test-NetConnection github.com -Port 443).TcpTestSucceeded     # True
```

**Gate 2:** PCs #2 and #3 have no Wi-Fi and no Internet; PC #4 has both addresses and only one default route; both SSH checks pass on the new addresses.

---

## Phase 3: Level 3.5 Firewall & Verification

Finish all router changes first: after this phase PC #4 can't reach `10.10.0.1` (by design; use PC #3).

### 3.1 Apply, at each PC's own keyboard **[admin]**

- [ ] **PC #2:**

```powershell
Set-Location 'C:\citadel'
powershell -ExecutionPolicy Bypass -File .\setup-firewall.ps1 -Role Plant -WhatIf          # preview
powershell -ExecutionPolicy Bypass -File .\setup-firewall.ps1 -Role Plant                  # apply + report
powershell -ExecutionPolicy Bypass -File .\setup-firewall.ps1 -Role Plant -VerifyOnly      # audit only
```

- [ ] **PC #3:**

```powershell
Set-Location 'C:\citadel'
powershell -ExecutionPolicy Bypass -File .\setup-firewall.ps1 -Role ControlRoom -WhatIf
powershell -ExecutionPolicy Bypass -File .\setup-firewall.ps1 -Role ControlRoom
powershell -ExecutionPolicy Bypass -File .\setup-firewall.ps1 -Role ControlRoom -VerifyOnly
```

- [ ] **PC #4:**

```powershell
Set-Location 'C:\Users\citadel\citadel'
powershell -ExecutionPolicy Bypass -File .\deploy\setup-firewall.ps1 -Role EnterpriseIT -WhatIf
powershell -ExecutionPolicy Bypass -File .\deploy\setup-firewall.ps1 -Role EnterpriseIT
powershell -ExecutionPolicy Bypass -File .\deploy\setup-firewall.ps1 -Role EnterpriseIT -VerifyOnly
```

- [ ] Each `-VerifyOnly` run ends with **All checks passed.** If it says *reboot required*, reboot and run it again.
- [ ] **All three PCs:** look for Block rules that Windows created when a Docker prompt was dismissed. They would override our Allow rules, so delete any that appear:

```powershell
Get-NetFirewallRule -Direction Inbound -Action Block -Enabled True | Where-Object DisplayName -like '*docker*'
```

### 3.2 First network checks, from PC #4 **[citadel]**

Only SSH is listening so far, so only SSH results mean anything yet. A closed port looks the same as a blocked one; the 502, 4840, 1883 and 8080 checks come in 4.5.

- [ ] Run and compare:

```powershell
(Test-NetConnection 10.10.0.20 -Port 22).TcpTestSucceeded     # True   PC #4 -> PC #3
(Test-NetConnection 10.10.0.10 -Port 22).TcpTestSucceeded     # False  PC #4 -> PC #2 directly: blocked
ssh -o BatchMode=yes citadel-plant hostname                   # citadel-plant, through PC #3
```

**Gate 3:** three `-VerifyOnly` reports all PASS; direct PC #4 → PC #2 is blocked while the hop through PC #3 works.

---

## Phase 4: Runner & Live End-to-End Smoke Test

### 4.1 Rehearse by hand first, from PC #4 **[citadel]**

Finds SSH or Docker problems without GitHub in the way. **Plant and Control Room only:** TimescaleDB keeps the password from its first start, so let the pipeline create the Enterprise IT stack with the real secret.

- [ ] Run:

```powershell
Set-Location "$HOME\citadel"
git pull
Copy-Item deploy\.env.example deploy\.env     # gitignored; the OT addresses and pins are already right
.\deploy\deploy-stack.ps1 -Target Plant -DryRun
.\deploy\deploy-stack.ps1 -Target Plant
.\deploy\deploy-stack.ps1 -Target ControlRoom
```

- [ ] Both end with `Deployed …`, and PC #3 shows the HMI at `http://localhost:8080` with COMMS OK.

### 4.2 GitHub secrets and variables

Repo → Settings → Secrets and variables → Actions.

- [ ] **Secrets:** `POSTGRES_PASSWORD` and `GRAFANA_ADMIN_PASSWORD` (new, strong, kept in a password manager)
- [ ] **Variables:** `PLANT_HOST` = `10.10.0.10` and `CONTROL_ROOM_HOST` = `10.10.0.20`. **Do not set `RUNNERS_READY` yet.**
- [ ] Settings → Actions → General: "Require approval for all outside collaborators" is still on. The repo is public and this runner sits inside the lab.

### 4.3 Register the runner on PC #4

- [ ] Repo → Settings → Actions → Runners → New self-hosted runner → Windows x64. **[admin]** Run GitHub's *Download* commands in `C:\actions-runner`, including the hash check.
- [ ] **[admin]** Configure it as a service running as `citadel`. Type that account's password when asked. Use the token from the page; it expires after an hour:

```powershell
Set-Location 'C:\actions-runner'
.\config.cmd --url https://github.com/dsl7-max/smr-it-ot-telemetry-sim --token <TOKEN> --name citadel-it --labels enterprise-it --runasservice --windowslogonaccount '.\citadel'
Get-Service 'actions.runner.*' | Select-Object Name, Status, StartType
```

The default service account would not work: it has neither `citadel`'s SSH keys nor its Docker Desktop.

- [ ] GitHub shows the runner as **Idle** with labels `self-hosted`, `Windows`, `X64`, `enterprise-it`. It must be the only runner.

### 4.4 Go live

- [ ] Set the repository variable `RUNNERS_READY` = `true`. **From now on, every push to `main` deploys to the real PCs.**
- [ ] On **PC #1**, push:

```powershell
git commit --allow-empty -m "US-406: first live deploy"
git push origin main
```

- [ ] In the Actions tab, `test` passes, then the three deploy jobs pass in order: Plant, Control Room, Enterprise IT.

### 4.5 End-to-end smoke test

- [ ] **[citadel] on PC #4:** run `plant_probe` **on PC #3** against PC #2. PC #3 doesn't normally hold the plant image, so copy the running version across first:

```powershell
$ref = docker -H ssh://citadel-plant inspect -f '{{.Config.Image}}' plant-virtual-plc
$tag = $ref.Split('@')[0]
docker pull $ref
docker tag $ref $tag
docker save -o "$env:TEMP\plant.tar" $tag
docker -H ssh://citadel-hmi load -i "$env:TEMP\plant.tar"
Remove-Item "$env:TEMP\plant.tar"
docker -H ssh://citadel-hmi run --rm --pull never $ref python -m simulators.plant_probe --host 10.10.0.10
```

- [ ] The probe reports PASS with Modbus and OPC UA values from the same scan. Paste the table into `agile/sprint-04.md`.
- [ ] **PC #3:** trigger the vault fault on the HMI. **PC #1:** the alarm appears on Grafana at `http://192.168.1.244:3000` within a few seconds. Clear the fault.
- [ ] Run every row of the [`network.md` §7](network.md#7-verification-plan-executed-in-us-406-sprint-4) matrix and fill in its Result column. With services running, the **False** rows are now real proof.
- [ ] **[citadel] on PC #4:** compare the clocks. More than a second or two of difference skews Grafana's data-freshness gauge and the latency figures:

```powershell
$q = "powershell -NoProfile -Command (Get-Date).ToUniversalTime().ToString('HH:mm:ss')"
(Get-Date).ToUniversalTime().ToString('HH:mm:ss'); ssh citadel-hmi $q; ssh citadel-plant $q
```

- [ ] Reboot all three PCs, touch nothing, and confirm that everything comes back healthy by itself.

**Gate 4 (US-406 done):** one push deployed all three stacks, the probe passed from PC #3, the matrix is complete, and the lab survives a reboot.

---

## Evidence

| Item | PC #2 | PC #3 | PC #4 |
|------|-------|-------|-------|
| Windows edition / version / build | | | |
| RAM | | | |
| Docker version, containerd store confirmed | | | |
| `setup-firewall.ps1 -VerifyOnly` result and date | | | |
| Clock difference from PC #4 | | | — |
| Healthy after an untouched reboot | | | |

First live deploy (Actions run link): · Probe result: · Date:

## PC #5 (optional): Executive Grafana Viewer

A spare PC that shows the executive dashboards and nothing else: browser only, on the home LAN, no containers and no OT access.

- [ ] Connect it to **home Wi-Fi or the home router only**. Never cable it to the R8000.
- [ ] No firewall change is needed. PC #4 already allows Grafana port 3000 from the whole home LAN (flow F3); PC #5 must not get the PC #1-only Postgres rule.
- [ ] Sign in to Grafana as admin from PC #1 and create a user with the **Viewer** role for PC #5 (Administration → Users and access → Users → New user). Don't use the admin account on PC #5.
- [ ] On PC #5, open the home dashboard full screen: `http://192.168.1.244:3000/?kiosk`. Set the browser to open it at sign-in.
- [ ] Check: the dashboard loads and refreshes, and the OT side is unreachable from PC #5. This must say **False**: `(Test-NetConnection 10.10.0.20 -Port 1883).TcpTestSucceeded`

## Troubleshooting

| Symptom | Likely cause and fix |
|---------|----------------------|
| SSH still asks for a password | `citadel` is an administrator on the target, or `authorized_keys` was saved as `.txt` or UTF-16. Recheck 1.2 and 1.5 |
| `ssh citadel-plant` fails with `posix_spawn` or `CreateProcessW failed` | Old Windows OpenSSH client. Finish Windows Update, or replace the `ProxyJump` line with `ProxyCommand C:\Windows\System32\OpenSSH\ssh.exe -W %h:%p citadel-hmi` |
| `Host key verification failed` in the deploy job | The host was never trusted as `citadel`, or `HostKeyAlias` is missing. Run the two `ssh` checks by hand as `citadel` on PC #4 |
| `docker` not recognised over SSH | `sshd` started before Docker was installed: `Restart-Service sshd` on the target |
| `error during connect` to an OT PC | Docker Desktop isn't running there. Check that `citadel` is signed in and autologon works |
| `Digest not found … after load` | The containerd image store is off on that PC (1.3) |
| `Refusing to deploy images without a name:tag@sha256 pin` | Manual run without `deploy\.env`, or a missing `*_IMAGE` line |
| `running scripts is disabled on this system` in the deploy job | Execution policy not set on PC #4 (1.6) |
| Deploy jobs stay queued | Runner service stopped, or the `enterprise-it` label is missing |
| `password authentication failed` in `it-ingestion` | The database was first created with another password. Restore that secret, or delete the `tsdb-data` volume (**erases history**) |

**To stop live deploys at any time:** set `RUNNERS_READY` to `false`.

**Known gap, time sync:** the air-gapped PCs have no time source, because the flow matrix allows no NTP. Until that changes, check the clocks before each demo and correct PCs #2/#3 by hand with `Set-Date` **[admin]**.
