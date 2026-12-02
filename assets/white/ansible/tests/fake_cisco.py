# fake_cisco.py - a pretend Cisco IOS or ASA box over SSH, for testing without real gear.
# It speaks ONLY the old SSH crypto the range gear uses (diffie-hellman-group1-sha1, ssh-rsa,
# aes128-cbc, hmac-sha1), so a test passes only if the client can still speak it too.
#
# It keeps a small running config in memory. "configure terminal" lets you add lines,
# "no LINE" removes one, "interface X" opens a section, "write memory" saves.
#
#   python3 fake_cisco.py PORT NAME ios|asa [--priv] [--user U --password P --enable E]
#
# --priv  the login lands at "#" (like the range gear: privilege 15). Without it, at ">".
# Needs paramiko. License: GPL-3.0, Dire Wolf Security.
from __future__ import annotations

import argparse
import hashlib
import socket
import threading

import paramiko

HOST_KEY = paramiko.RSAKey.generate(2048)

START_CONFIG = {
    "ios": [
        "version 12.2",
        "hostname NAME",
        "username dwadmin privilege 15 secret 5 $1$abcd$HIDDEN",
        "interface FastEthernet0/1",
        " description uplink",
        "ip access-list standard MGMT-ONLY",
        " permit 172.16.12.0 0.0.0.255",
        "line vty 0 4",
        " transport input ssh",
    ],
    "asa": [
        "ASA Version 9.8(4)",
        "hostname NAME",
        "interface Management1/1",
        " management-only",
        " nameif management",
        "ssh 10.0.0.5 255.255.255.255 management",
        "route management 10.0.0.0 255.255.255.0 10.9.9.1 1",
    ],
}

VERSION = {
    "ios": "Cisco IOS Software, C3750 Software (C3750-IPBASEK9-M), Version 12.2(55)SE12\r\n"
           "NAME uptime is 3 days\r\nSystem image file is \"flash:c3750.bin\"\r\n"
           "cisco WS-C3750V2-48PS (PowerPC405) processor\r\n",
    "asa": "Cisco Adaptive Security Appliance Software Version 9.8(4)\r\n"
           "NAME up 3 days\r\nHardware:   FPR-2110\r\n",
}


class Device:
    """One pretend device: its config and its saved copy."""

    def __init__(self, name: str, kind: str):
        self.name = name
        self.kind = kind
        self.running = [line.replace("NAME", name) for line in START_CONFIG[kind]]
        self.saved = list(self.running)
        self.lock = threading.Lock()

    def show_run(self, saved: bool = False) -> str:
        body = "\r\n".join(self.saved if saved else self.running)
        if self.kind == "ios":
            return "Building configuration...\r\n\r\nCurrent configuration : 999 bytes\r\n!\r\n" + body + "\r\n!\r\nend\r\n"
        lines = self.saved if saved else self.running
        checksum = hashlib.md5("\n".join(lines).encode()).hexdigest()
        # Like a real ASA: only the saved copy shows a checksum line.
        tail = "\r\nCryptochecksum:" + checksum if saved else ""
        return ": Saved\r\n:\r\n" + body + tail + "\r\n: end\r\n"

    def add(self, line: str, section: str | None) -> None:
        """Add a config line, at the top or inside a section (like 'interface X')."""
        with self.lock:
            if section is None:
                if line not in self.running:
                    self.running.append(line)
                return
            child = " " + line
            if section not in self.running:
                self.running.append(section)
            at = self.running.index(section) + 1
            while at < len(self.running) and self.running[at].startswith(" "):
                if self.running[at] == child:
                    return
                at += 1
            self.running.insert(at, child)

    def remove(self, line: str, section: str | None) -> None:
        """'no LINE': take a line out (and its children, if it is a section)."""
        with self.lock:
            target = line if section is None else " " + line
            if target not in self.running:
                return
            at = self.running.index(target)
            end = at + 1
            if section is None:
                while end < len(self.running) and self.running[end].startswith(" "):
                    end += 1
            del self.running[at:end]


class Server(paramiko.ServerInterface):
    def __init__(self, user: str, password: str):
        self.user = user
        self.password = password

    def check_auth_password(self, username, password):
        if (username, password) == (self.user, self.password):
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def get_allowed_auths(self, username):
        return "password"

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED

    def check_channel_pty_request(self, *args):
        return True

    def check_channel_shell_request(self, channel):
        return True


def read_line(ch, buf: list[str], echo: bool = True) -> str | None:
    """Read one line from the client. None = the client hung up."""
    while "\r" not in buf[0] and "\n" not in buf[0]:
        data = ch.recv(1024)
        if not data:
            return None
        buf[0] += data.decode(errors="replace")
    text = buf[0].replace("\r\n", "\n").replace("\r", "\n")
    line, rest = text.split("\n", 1)
    buf[0] = rest
    if echo:
        ch.send(line + "\r\n")
    return line.strip()


def session(sock, dev: Device, args) -> None:
    t = paramiko.Transport(sock)
    opts = t.get_security_options()
    opts.kex = ("diffie-hellman-group1-sha1",)
    opts.ciphers = ("aes128-cbc",)
    opts.key_types = ("ssh-rsa",)
    opts.digests = ("hmac-sha1",)
    t.add_server_key(HOST_KEY)
    t.start_server(server=Server(args.user, args.password))
    ch = t.accept(20)
    if ch is None:
        return
    priv = args.priv
    mode = "exec"          # exec, config, or the section line (e.g. "interface Fa0/1")
    buf = [""]

    def prompt() -> str:
        if mode == "exec":
            return dev.name + ("#" if priv else ">")
        if mode == "config":
            return dev.name + "(config)#"
        word = "config-if" if mode.startswith("interface") else "config-sub"
        return dev.name + "(" + word + ")#"

    ch.send("\r\n" + prompt())
    while True:
        line = read_line(ch, buf)
        if line is None:
            break
        out = run(dev, line, mode, priv)
        if out == "HANGUP":
            break
        if out == "ENABLE":
            ch.send("Password: ")
            secret = read_line(ch, buf, echo=False)
            ch.send("\r\n")
            if secret == args.enable:
                priv = True
            else:
                ch.send("% Access denied\r\n")
            out = ""
        elif isinstance(out, tuple):
            mode, out = out
        ch.send(out + prompt())
    ch.close()
    t.close()


def run(dev: Device, line: str, mode: str, priv: bool):
    """Do one command. Returns text, or (new_mode, text), or HANGUP / ENABLE."""
    if mode == "exec" and " | include " in line:
        command, word = line.split(" | include ", 1)
        out = run(dev, command, mode, priv)
        if not isinstance(out, str):
            return out
        keep = [x for x in out.split("\r\n") if word.strip().lower() in x.lower()]
        return "".join(x + "\r\n" for x in keep)
    if line == "":
        return ""
    if line in ("exit", "quit", "logout") and mode == "exec":
        return "HANGUP"
    if mode == "exec":
        if line == "enable":
            return "" if priv else "ENABLE"
        if line.startswith("terminal ") or line == "no terminal pager":
            return ""
        if line.startswith("show version"):
            return VERSION[dev.kind].replace("NAME", dev.name)
        if line.startswith("show run"):
            if not priv:
                return "% Invalid input detected at '^' marker.\r\n"
            return dev.show_run()
        if line.startswith(("show start", "show configuration")):
            return dev.show_run(saved=True) if priv else "% Invalid input detected at '^' marker.\r\n"
        if line.startswith("show "):
            return ""
        if not priv:
            return "% Invalid input detected at '^' marker.\r\n"
        if line in ("configure terminal", "conf t"):
            return ("config", "Enter configuration commands, one per line.  End with CNTL/Z.\r\n")
        if line in ("write memory", "write mem", "copy running-config startup-config", "wr"):
            dev.saved = list(dev.running)
            return "Building configuration...\r\n[OK]\r\n"
        return "% Invalid input detected at '^' marker.\r\n"
    # Config mode.
    if line == "end":
        return ("exec", "")
    if line == "exit":
        return ("exec", "") if mode == "config" else ("config", "")
    section = None if mode == "config" else mode
    if line.startswith("no "):
        dev.remove(line[3:], section)
        return ""
    opens_section = line.startswith(("interface ", "ip access-list ", "line ", "router ", "object "))
    if opens_section:
        dev.add(line, None)
        return (line, "")
    dev.add(line, section)
    return ""


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("port", type=int)
    p.add_argument("name")
    p.add_argument("kind", choices=["ios", "asa"])
    p.add_argument("--priv", action="store_true")
    p.add_argument("--user", default="dwadmin")
    p.add_argument("--password", default="pw1")
    p.add_argument("--enable", default="en1")
    p.add_argument("--listen", default="127.0.0.1")
    args = p.parse_args()
    dev = Device(args.name, args.kind)
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((args.listen, args.port))
    s.listen(5)
    while True:
        conn, _ = s.accept()
        threading.Thread(target=session, args=(conn, dev, args), daemon=True).start()


if __name__ == "__main__":
    main()
