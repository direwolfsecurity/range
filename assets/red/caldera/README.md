# caldera.lab — the Dire Wolf red cell (MITRE Caldera)

Caldera is the automated red team for the range. It runs ATT&CK techniques as scheduled
"operations" against the student company networks, and every action it takes is recorded so the
defense side can be graded against it (see the red plan in the `learn` repo,
`paths/company-ladder/red-side.md`, and the CCDC-style defense event plan).

- **Address:** `caldera.lab` → `172.16.13.10`, on **REDCELL** (VLAN 130), gateway `172.16.13.254`.
- **Console/API:** `http://caldera.lab:8888` — plain HTTP for now, like the rest of the range.
- **Agent group:** `redcell`. The Kali phone-home package (`direwolf-redcell`) joins its sandcat
  agents to this group, so Caldera can run plays *from* the Kali boxes.
- **No Docker, no internet.** The box needs nothing from the internet once the bundle is built.

The red cell runs only in CLOSED or RED TEAM mode, under signed rules of engagement. No real
malware, ever (see `../README.md` and the rules of engagement).

## Why there is an offline "bundle"

The range is air-gapped. Caldera normally, at install and first start, clones its plugins from
GitHub, builds its web UI with Node/npm, fetches the Atomic Red Team library, and compiles its
agent with Go. None of that can happen offline. So we do it **once, on a machine that still has
internet** (`bundle.sh`), and pack the result into one `caldera-bundle-<version>.tar.gz`:

- the pinned Caldera tree with every plugin,
- the **built** Magma (Vue) web UI,
- the Atomic Red Team library pre-cloned into the `atomic` plugin,
- the **sandcat agent pre-compiled** for Linux.

Because the agent is pre-compiled, the range box needs **no Go and no Node** — Caldera just serves
the ready binary. Only the Python wheels are fetched at install time, and those come from the range
mirror (`mirror.lab`), so the install itself is fully offline.

## Build it — step by step

Tim: when you paste a block into the pve5 web Shell, run `pct enter <ID>` on its own line first and
wait for the container's prompt, or the rest of the block gets swallowed.

### 1. Make the bundle (on a machine with internet — your home build host or laptop)

Needs `git`, `go`, `node` + `npm`, `python3`. From this folder:

```bash
bash bundle.sh            # shows what it will do
bash bundle.sh --go       # builds caldera-bundle-5.3.0.tar.gz (takes a while; the Atomic repo is ~1 GB)
```

### 2. Create the container (on pve5, as root)

Copy this repo onto pve5 (it is already at `/root/range` for the grey core) and:

```bash
cd /root/range/assets/red/caldera
bash create-ct.sh         # shows what it will do
bash create-ct.sh --go    # makes CT 120 at 172.16.13.10 on REDCELL and starts it
```

Edit `caldera.conf` first if `CT_ID` 120 is taken or you want a different size.

### 3. Get the bundle and this folder into the container, then install

```bash
# from pve5, push the bundle and asset into the new container:
pct push 120 /root/caldera-bundle-5.3.0.tar.gz /root/caldera-bundle-5.3.0.tar.gz
tar czf /tmp/caldera-asset.tgz -C /root/range/assets/red caldera && pct push 120 /tmp/caldera-asset.tgz /root/caldera-asset.tgz

pct enter 120
# (now at the container's prompt)
mkdir -p /root/caldera && tar xzf /root/caldera-asset.tgz -C /root
cd /root/caldera
bash install.sh           # shows what it will do
bash install.sh --go      # installs, generates credentials, starts caldera.service
```

### 4. Register the name and check

```bash
bash install.sh --registrar      # prints the two lines to run on root-a (the registrar)
# ...run those on root-a...
sleep 20
bash install.sh --check          # service, HTTP, agent download, Atomic abilities, DNS
cat /root/caldera-secrets        # your red/blue logins and API tokens — shown once, not in git
```

Then open `http://caldera.lab:8888` from WHITECELL or REDCELL and log in as **red**.

## The red ledger

`tools/ledger-export.py` turns Caldera's operations into the red ledger the defense scoring needs:
one row per action with time, team, target, ATT&CK tactic/technique, ability, command, status and a
clip of the result. Standard library only.

```bash
sudo python3 tools/ledger-export.py --out /opt/direwolf/ledger/red-ledger.csv
# or against a remote server, with JSON:
python3 tools/ledger-export.py --url http://caldera.lab:8888 --key RED_TOKEN --format json
```

"team" comes from the agent group the operation ran against (`redcell` for the shared automated
plays). For per-team plays, name the operation after the team and pass `--team-from-operation`, or
give each team its own group. ForgeRange will later pull this CSV (or call the same API) into the
event scoreboard; nothing on the ForgeRange side is built yet.

## Security notes

- The `conf/local.yml` secrets (API tokens, red/blue passwords) are generated on the box at install
  and saved **root-only** in `/root/caldera-secrets`. Nothing secret is in this repo.
- Agents download sandcat from Caldera's own `/file/download`; **no API token is placed on any
  agent host** (the Kali package relies on this).
- REDCELL reaches the student networks through the core; keep Caldera's reach limited to CLOSED /
  RED TEAM windows with the core ACLs, not by anything on this box.

## Files

| File | What it is |
|---|---|
| `caldera.conf` | All settings: version, container, address, port, group, mirror. |
| `create-ct.sh` | Makes the REDCELL container on pve5. |
| `bundle.sh` | Makes the offline bundle on an internet machine. |
| `install.sh` | Installs/`--check`/`--registrar` inside the container. |
| `systemd/caldera.service` | The service unit (templated by `install.sh`). |
| `tools/ledger-export.py` | Exports operations as the red ledger (CSV/JSON). |

Caldera is Apache-2.0 (MITRE); these Dire Wolf wrapper scripts are GPL-3.0.
