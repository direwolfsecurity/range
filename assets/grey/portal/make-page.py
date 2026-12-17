#!/usr/bin/env python3
"""make-page.py - build the player portal page (index.html) from links.conf.

Usage:  python3 make-page.py links.conf OUT.html --title "Range portal" [--forgerange URL]

One page, no outside files: the style and the small script are inside it, so it
works with no internet and no CDN. install.sh runs this; you do not need to.

License: GPL-3.0, Dire Wolf Security.
"""

from __future__ import annotations

import argparse
import html
import sys

LINK_PREFIXES = ("http://", "https://")


def read_links(path: str) -> list[dict]:
    """The entries of links.conf, in order. Stops with a clear message on a bad line."""
    entries = []
    with open(path, encoding="utf-8") as f:
        for number, raw in enumerate(f, start=1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = [p.strip() for p in line.split("|")]
            if len(parts) != 4 or not all(parts[:3]):
                sys.exit(f"links.conf line {number}: want 'group | name | address | what it is for'")
            group, name, address, text = parts
            entries.append({"group": group, "name": name, "address": address, "text": text})
    return entries


def grouped(entries: list[dict]) -> dict[str, list[dict]]:
    """Entries by group, groups in the order they first appear."""
    out: dict[str, list[dict]] = {}
    for entry in entries:
        out.setdefault(entry["group"], []).append(entry)
    return out


def card(entry: dict) -> str:
    e = {k: html.escape(v) for k, v in entry.items()}
    if entry["address"].startswith(LINK_PREFIXES):
        return (
            f'<a class="card" href="{e["address"]}" data-check="{e["address"]}">'
            f'<span class="name">{e["name"]}</span>'
            f'<span class="addr">{e["address"]}</span>'
            f'<span class="text">{e["text"]}</span>'
            f'<span class="state">checking...</span></a>'
        )
    return (
        f'<div class="card info">'
        f'<span class="name">{e["name"]}</span>'
        f'<span class="addr">{e["address"]}</span>'
        f'<span class="text">{e["text"]}</span></div>'
    )


STYLE = """
:root { --bg:#0f1418; --panel:#182127; --line:#2b3a44; --text:#e6edf1; --dim:#9fb0ba; --accent:#4fc3d9; --warn:#e0a63a; }
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text); font: 16px/1.45 system-ui, "Segoe UI", Roboto, sans-serif; }
header { padding: 24px 28px 8px; }
h1 { margin: 0 0 4px; font-size: 28px; }
header p { margin: 0; color: var(--dim); }
#me { margin: 14px 28px 0; padding: 10px 14px; border: 1px solid var(--line); background: var(--panel); border-radius: 4px; color: var(--dim); }
#me b { color: var(--text); font-family: ui-monospace, Consolas, monospace; }
main { padding: 8px 28px 32px; }
h2 { font-size: 15px; text-transform: uppercase; letter-spacing: .12em; color: var(--dim); margin: 26px 0 10px; }
.grid { display: grid; gap: 12px; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); }
.card { display: flex; flex-direction: column; gap: 4px; padding: 14px; border: 1px solid var(--line); background: var(--panel); border-radius: 4px; color: inherit; text-decoration: none; }
a.card:hover, a.card:focus { border-color: var(--accent); outline: none; }
.name { font-weight: 600; font-size: 17px; }
.addr { font-family: ui-monospace, Consolas, monospace; font-size: 14px; color: var(--accent); word-break: break-all; }
.info .addr { color: var(--text); }
.text { color: var(--dim); font-size: 14px; }
.state { margin-top: auto; padding-top: 6px; font-size: 12px; color: var(--dim); }
.state.down { color: var(--warn); }
footer { padding: 0 28px 28px; color: var(--dim); font-size: 13px; }
#status { margin: 14px 28px 0; padding: 10px 14px; border: 1px solid var(--line); background: var(--panel); border-radius: 4px; }
#status .head { color: var(--dim); font-size: 13px; margin-bottom: 6px; }
#status .row { display: flex; flex-wrap: wrap; gap: 6px 14px; }
#status .svc { font-size: 14px; white-space: nowrap; }
#status .svc::before { content: "\\25CF  "; color: var(--accent); }
#status .svc.down::before, #status .svc.degraded::before { color: var(--warn); }
#status .svc.unknown::before { color: var(--dim); }
#status .svc.down, #status .svc.degraded { color: var(--warn); }
"""

# The browser checks each link: a reply of any kind = it answers. "no-cors"
# so another site's answer is allowed (the page cannot read it, only see that
# it came). The "You are" line asks geoip.lab, which allows any range page.
SCRIPT = """
for (const el of document.querySelectorAll("[data-check]")) {
  const state = el.querySelector(".state");
  const stop = new AbortController();
  const timer = setTimeout(() => stop.abort(), 5000);
  fetch(el.dataset.check, { mode: "no-cors", cache: "no-store", signal: stop.signal })
    .then(() => { state.textContent = "answers"; })
    .catch(() => { state.textContent = "no answer from here"; state.classList.add("down"); })
    .finally(() => clearTimeout(timer));
}
// Range status: status/status.json, fetched from the service checker every minute by
// direwolf-portal-status.timer. Older than 3 minutes = the checker isn't answering.
const box = document.getElementById("status");
if (box) {
  const WORDS = { up: "up", degraded: "partly down", down: "down", unknown: "not checked yet", waiting: "waiting" };
  const show = () => fetch("status/status.json", { cache: "no-store" })
    .then((r) => r.json())
    .then((s) => {
      const head = box.querySelector(".head");
      const row = box.querySelector(".row");
      row.textContent = "";
      const age = (Date.now() - Date.parse(s.now)) / 1000;
      const bad = s.services.filter((x) => x.state === "down" || x.state === "degraded");
      head.textContent = age > 180
        ? "Range status: not fresh (the service checker hasn't answered for " + Math.round(age / 60) + " minutes)."
        : bad.length ? "Range status: " + bad.length + " service(s) down. Your teacher can see it too."
        : "Range status: everything is up.";
      for (const x of s.services) {
        const el = document.createElement("span");
        el.className = "svc " + x.state;
        el.textContent = x.title + ": " + (WORDS[x.state] || x.state);
        row.append(el);
      }
    })
    .catch(() => { box.querySelector(".head").textContent = "Range status: not available yet."; });
  show();
  setInterval(show, 60000);
}
fetch("http://geoip.lab/whoami", { cache: "no-store" })
  .then((r) => r.json())
  .then((me) => {
    const where = [me.city, me.country_name].filter(Boolean).join(", ");
    const line = document.getElementById("me");
    line.textContent = "You are ";
    const ip = document.createElement("b");
    ip.textContent = me.ip;
    line.append(ip);
    if (where) line.append(". The range map puts you in " + where + (me.as_org ? ", on " + me.as_org : "") + ".");
  })
  .catch(() => { document.getElementById("me").textContent = "Your address: geoip.lab did not answer."; });
"""


STATUS_BOX = '<div id="status"><div class="head">Range status: asking the service checker...</div><div class="row"></div></div>'


def page(title: str, entries: list[dict], forgerange: str, status: bool = False) -> str:
    if forgerange:
        entries = [{"group": "Start here", "name": "ForgeRange", "address": forgerange,
                    "text": "Your labs, paths, practice and team."}] + entries
    sections = []
    for group, items in grouped(entries).items():
        cards = "\n".join(card(e) for e in items)
        sections.append(f"<h2>{html.escape(group)}</h2>\n<div class=\"grid\">\n{cards}\n</div>")
    body = "\n".join(sections)
    t = html.escape(title)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{t}</title>
<style>{STYLE}</style>
</head>
<body>
<header>
<h1>{t}</h1>
<p>Every site you need on the range, in one place. Nothing here needs the internet.</p>
</header>
{STATUS_BOX if status else ""}
<div id="me">Your address: asking geoip.lab...</div>
<main>
{body}
</main>
<footer>Dire Wolf Security range. This page: range repo, assets/grey/portal.</footer>
<script>{SCRIPT}</script>
</body>
</html>
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the player portal page from links.conf.")
    parser.add_argument("links")
    parser.add_argument("out")
    parser.add_argument("--title", default="Range portal")
    parser.add_argument("--forgerange", default="")
    parser.add_argument("--status", action="store_true", help="add the Range status strip")
    args = parser.parse_args()
    if args.forgerange and not args.forgerange.startswith(LINK_PREFIXES):
        sys.exit("FORGERANGE_URL must start with http:// or https://")
    entries = read_links(args.links)
    if not entries:
        sys.exit("links.conf has no entries.")
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(page(args.title, entries, args.forgerange, args.status))


if __name__ == "__main__":
    main()
