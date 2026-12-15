"""Rendering of ``ping`` and ``telnet`` (doc §26)."""

from __future__ import annotations

from netlab.devices.base import Device
from netlab.network.reachability import can_ping, connect_to_port
from netlab.network.state import NetworkState


def ping(state: NetworkState, device: Device, address: str) -> str:
    """Render the result of five echos, as IOS does.

    It never says why a ping failed: finding out is the exercise. Round-trip
    times are left out because nothing is timed.
    """
    answered = 5 if can_ping(state, device.node_id, address) else 0
    return "\n".join(
        [
            "Type escape sequence to abort.",
            f"Sending 5, 100-byte ICMP Echos to {address}, timeout is 2 seconds:",
            "!" * answered + "." * (5 - answered),
            f"Success rate is {answered * 20} percent ({answered}/5)",
        ]
    )


def telnet(state: NetworkState, device: Device, address: str, port: int) -> str:
    """Render an attempt to open a TCP port, the usual way to test one.

    There is nothing to talk to, so an open connection is closed at once.
    """
    trying = f"Trying {address}, {port} ..."
    accepted = connect_to_port(state, device.node_id, address, port)
    if accepted is None:
        return f"{trying}\n% Connection timed out; remote host not responding"
    if not accepted:
        return f"{trying}\n% Connection refused by remote host"
    return f"{trying} Open\n[Connection to {address} closed by foreign host]"


__all__ = ["ping", "telnet"]
