# Grey core check (status board)

One command, run from the Kali desktop, that checks every core grey asset from the outside and prints a status board:
is each server up, and is it set up right? It is safe to screenshot: no passwords, keys or school names, and
`--hide-ips` takes the addresses off too.

License: CC BY-SA 4.0 for this guide, GPL-3.0 for the script. Dire Wolf Security.

## What it checks

| Asset | Address | Checks |
|---|---|---|
| resolver | 172.16.11.10 | answers DNS and recurses for this machine; the root it sees is ours (a/b.root-servers.net), not the real internet's; `a.root-servers.net` points to root-a |
| root-a | 172.16.11.11 | authoritative for `.`; lists both roots; hosts the registrar TLDs (`com net org edu gov lab`) |
| root-b | 172.16.11.12 | the same, plus the same zone serial as root-a (zone transfer works) |
| nic.lab (registrar) | 172.16.11.11 | `nic.lab` resolves to root-a; the web site answers |
| reverse-dns | 172.16.11.13 | authoritative for `in-addr.arpa`; the roots send `arpa` to it; a PTR lookup through the resolver works |
| ca.lab | 172.16.11.20 | name; root download (shows its SHA-256 fingerprint); HTTPS trusted by that root, and days left on the cert; ACME directory |
| check.lab | 172.16.11.30 | name; the real-world check names (msftconnecttest, gstatic, apple, firefox, gnome ...) resolve to it; all 11 OS "am I online?" pages answer correctly |
| whois.lab | 172.16.11.43 | name; whois on port 43; RDAP; `whois.arin.net` and friends point to it |
| geoip.lab | 172.16.11.50 | name; `/whoami` knows where you are; the databases download; the geoipupdate endpoint answers |

Then a **live DNS walk**: it asks root-a directly and follows the referrals by hand (no resolver, no cache),
once for a name (`whois.lab`) and once backwards for an address (`172.16.11.30` → `check.lab` via `arpa`).

Not checked yet: the NTP/time server (add it when it is built), MQTT and the map server.

### What the words mean

| Status | Meaning |
|---|---|
| **ONLINE** | Every check passed. |
| **DEGRADED** | It answers, but some checks failed. The failed ones are listed under it with the reason. |
| **DOWN** | The machine answers but its service does not (port closed), or every check failed. |
| **PENDING** | Nothing answers at its address at all, so it is treated as "not built yet". Use `--strict` once everything is built, so a dead server shows as DOWN instead. |

At the bottom: **CORE STABLE** (nothing down or degraded), **CORE DEGRADED** or **CORE DOWN**.

## Run it

On the Kali desktop (it only needs Python 3, which Kali has; no root, no pip, no Docker):

```
git clone --depth 1 --filter=blob:none --sparse https://github.com/direwolfsecurity/range.git
cd range
git sparse-checkout set assets/white/core-check
cd assets/white/core-check
python3 core-check.py
```

Later, to get the newest version: `cd ~/range && git pull`.

| Option | What it does |
|---|---|
| `-v` | Show the detail line for every check (serials, fingerprint, who whois says owns the resolver ...). |
| `--rounds 5` | Run everything 5 times back to back. An asset is only ONLINE if it passed every round. Good proof of "stable". |
| `--hide-ips` | Replace every IP address with `x.x.x.x`. |
| `--strict` | No PENDING: anything that does not answer is DOWN. |
| `--color \| tee board.txt` | Keep the colors when saving to a file. |

The exit code is 0 when everything that is built works, and 1 otherwise, so it can run from cron or a script.

## For a screenshot

Make the terminal at least 80 columns wide and use a dark theme. Then:

```
clear; python3 core-check.py --rounds 3
```

## Change an address

The addresses and names are at the top of `core-check.py`, under `EDIT THESE`. If you posted the CA root fingerprint
in the room, paste it into `CA_FINGERPRINT` and the check fails if the CA ever hands out a different root.
