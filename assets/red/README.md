# Red cell assets

Red assets are attack tooling and red team infrastructure. One folder per asset; see `..\README.md` for the layout.

Red work runs only in CLOSED or RED TEAM mode, under signed rules of engagement. No real malware, ever.

Assets:

- `caldera/` — **the red cell automation server (MITRE Caldera), caldera.lab 172.16.13.10 on
  REDCELL.** Runs ATT&CK techniques as scheduled operations against the student companies and logs
  every action to the red ledger (for the defense event scoring). Offline install via a prebuilt
  bundle; no Docker, no internet, no Go/Node on the range box. See `caldera/README.md`.

Still expected (not started):

- Kali build for seats (.100 on each seat's outside network) — agents join Caldera's `redcell`
  group via the `direwolf-redcell` phone-home package.
- Outside red team access notes (REDTEAM-VPN, 10.250.250.0/24)
- Attack playbooks / the mapping of red-side.md plays to Caldera adversaries and schedules
