"""The server's own network, seen from inside the container: which ports are
taken and which addresses it has. Read from the host's /proc (mounted at
/host/proc), so no command has to run on the host."""
from __future__ import annotations

import ipaddress
import os
import re


def _proc(name: str) -> str:
    base = "/host/proc/1/net/" if os.path.isdir("/host/proc/1") else "/proc/net/"
    try:
        with open(base + name) as fh:
            return fh.read()
    except OSError:
        return ""


def listening() -> set[int]:
    """Every TCP port something on the server listens on."""
    ports = set()
    for line in (_proc("tcp") + _proc("tcp6")).splitlines():
        cols = line.split()
        if len(cols) > 3 and cols[3] == "0A":
            ports.add(int(cols[1].rsplit(":", 1)[1], 16))
    return ports


def addresses() -> list[str]:
    """The server's own IPv4 addresses."""
    found = re.findall(r"\|-- ([\d.]+)\n\s+/32 host LOCAL", _proc("fib_trie"))
    return sorted({a for a in found if not a.startswith("127.")})


def public_ipv4() -> str:
    """An address of this server the whole internet can reach, "" behind a
    home router. Decides whether publishing a port is a local matter."""
    return next((a for a in addresses() if ipaddress.ip_address(a).is_global), "")


def public_ipv6() -> list[str]:
    """The server's lasting public IPv6 addresses (not the privacy ones, which
    change every day)."""
    out = []
    for line in _proc("if_inet6").splitlines():
        cols = line.split()
        if len(cols) > 4 and cols[3] == "00" and not int(cols[4], 16) & 0x01:
            address = ipaddress.ip_address(bytes.fromhex(cols[0]))
            if address.is_global:
                out.append(str(address))
    return out


def free_port(wanted: int, taken: set[int] | None = None) -> int:
    """`wanted`, or the next port nobody uses."""
    taken = listening() if taken is None else taken
    return next((p for p in range(wanted, min(wanted + 500, 65536)) if p not in taken), wanted)
