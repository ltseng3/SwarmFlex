"""A transport port and a deterministic in-process reference implementation.

InMemoryTransport is an experiment harness, not a secure distributed deployment.
The SwarmAgents codec in adapters/swarmagents.py is the external integration seam.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict

from .contracts import WireMessage
from .ports import MessageHandler


class TransportUnavailable(ConnectionError):
    pass


class InMemoryTransport:
    def __init__(self) -> None:
        self._handlers: dict[str, MessageHandler] = {}
        self.unreachable: set[str] = set()
        self.fail_once: set[tuple[str, str]] = set()  # (receiver, message_kind)
        self.trace: list[dict] = []
        self.counts: dict[str, int] = defaultdict(int)

    def register(self, endpoint: str, handler: MessageHandler) -> None:
        if endpoint in self._handlers:
            raise ValueError(f"duplicate endpoint {endpoint}")
        self._handlers[endpoint] = handler

    def request(self, message: WireMessage) -> WireMessage:
        self.counts[message.kind] += 1
        self.trace.append({
            "kind": message.kind, "from": message.sender, "to": message.receiver,
            "at_s": message.sent_at_s, "correlation_id": message.correlation_id,
            # Deliberately do not log private payloads.
        })
        key = (message.receiver, message.kind)
        if key in self.fail_once:
            self.fail_once.remove(key)
            raise TransportUnavailable(f"injected lost connection to {message.receiver}")
        if message.receiver in self.unreachable or message.receiver not in self._handlers:
            raise TransportUnavailable(f"{message.receiver} unreachable")
        # Reconstruct the envelope as it would cross a serialization boundary.
        received = WireMessage(**asdict(message))
        reply = self._handlers[message.receiver].receive(received)
        if reply.receiver != message.sender or reply.correlation_id != message.correlation_id:
            raise ValueError("invalid reply correlation")
        return WireMessage(**asdict(reply))
