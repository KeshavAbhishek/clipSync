from __future__ import annotations

import hmac
import re
import socket
import threading

from .config import AppConfig

DISCOVERY_PORT = 8764
PROBE = re.compile(rb"(clipsync-v1|clipsync-join-v1) ([0-9a-f]{32})")


class DiscoveryResponder(threading.Thread):
    """Answer LAN probes with proof of the existing pairing token."""

    def __init__(self, config: AppConfig) -> None:
        super().__init__(daemon=True)
        self.config = config
        self.stopped = threading.Event()

    def stop(self) -> None:
        self.stopped.set()

    def run(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
            try:
                listener.bind(("0.0.0.0", DISCOVERY_PORT))
            except OSError as exc:
                print(f"ClipSync LAN discovery unavailable: {exc}")
                return
            listener.settimeout(0.5)
            while not self.stopped.is_set():
                try:
                    packet, peer = listener.recvfrom(256)
                    match = PROBE.fullmatch(packet)
                    if not match:
                        continue
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as reply:
                        reply.connect(peer)
                        ip = reply.getsockname()[0]
                        payload = b" ".join((match[2], ip.encode(), str(self.config.port).encode()))
                        if match[1] == b"clipsync-join-v1":
                            reply.send(payload)
                            continue
                        proof = hmac.new(self.config.token.encode(), payload, "sha256").hexdigest()
                        reply.send(payload + b" " + proof.encode())
                except OSError:
                    continue
