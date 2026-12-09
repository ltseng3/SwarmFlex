"""SwarmAgents ConsensusMessage codec and integration bridge.

The stock SwarmAgents server dispatches generic protobuf envelopes to
observer.on_message(msg). Install bridge.on_message in that dispatch path.
The bridge relies on an injected SendMessage RPC sender; it does not import or
patch SwarmAgents, and does not offer a preconfigured insecure transport.

IMPORTANT: The stock SwarmAgents server currently uses insecure gRPC. An
external deployment must add authenticated transport and peer authorization.
"""

from __future__ import annotations

import json
import threading
from dataclasses import asdict
from typing import Any, Callable, Mapping

from ..contracts import WireMessage, SCHEMA_VERSION
from ..ports import MessageHandler
from ..transport import TransportUnavailable

PREFIX = f"swarmflex.v{SCHEMA_VERSION}."


class SwarmAgentsEnvelopeCodec:
    @staticmethod
    def encode(message: WireMessage) -> dict[str, Any]:
        """Map onto swarm/comm/consensus.proto ConsensusMessage fields."""
        return {
            "sender_id": message.sender,
            "receiver_id": message.receiver,
            "message_type": PREFIX + message.kind,
            "payload": json.dumps(asdict(message), sort_keys=True, separators=(",", ":")),
            "timestamp": message.sent_at_s,
        }

    @staticmethod
    def decode(envelope: Mapping[str, Any]) -> WireMessage:
        message_type = str(envelope["message_type"])
        if not message_type.startswith(PREFIX):
            raise ValueError("not a SwarmFlex message")
        raw = envelope["payload"]
        payload = json.loads(raw) if isinstance(raw, str) else raw  # Observer already decoded JSON
        msg = WireMessage(**payload)
        if (msg.kind != message_type[len(PREFIX):]
                or msg.sender != envelope["sender_id"]
                or msg.receiver != envelope["receiver_id"]
                or msg.sent_at_s != int(envelope["timestamp"])):
            raise ValueError("envelope/payload mismatch")
        return msg


class SwarmAgentsMessageBridge:
    """Request/reply correlation on top of SwarmAgents' one-way SendMessage RPC.

    send_envelope must perform authenticated delivery of a populated
    `ConsensusMessage` (or its equivalent) to envelope['receiver_id'].
    Call on_message() from SwarmAgents' observer whenever an envelope arrives.
    No global queue or cross-site workload data is introduced.
    """

    def __init__(
        self,
        local_id: str,
        send_envelope: Callable[[dict[str, Any]], None],
        handler: MessageHandler | None = None,
        timeout_s: float = 3.0,
    ) -> None:
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        self.local_id = local_id
        self.send_envelope = send_envelope
        self.handler = handler
        self.timeout_s = timeout_s
        self._lock = threading.Lock()
        self._pending: dict[tuple[str, str], tuple[threading.Event, list[WireMessage]]] = {}

    def request(self, message: WireMessage) -> WireMessage:
        if message.sender != self.local_id:
            raise ValueError("request sender does not match local bridge")
        key = (message.receiver, message.correlation_id)
        pending: list[WireMessage] = []
        event = threading.Event()
        with self._lock:
            if key in self._pending:
                raise ValueError("duplicate in-flight correlation ID")
            self._pending[key] = (event, pending)
        try:
            self.send_envelope(SwarmAgentsEnvelopeCodec.encode(message))
            if not event.wait(self.timeout_s):
                raise TransportUnavailable("peer response timeout")
            return pending[0]
        finally:
            with self._lock:
                self._pending.pop(key, None)

    def on_message(self, envelope: Mapping[str, Any]) -> bool:
        """True iff the envelope belongs to SwarmFlex, for chained dispatch."""
        if not str(envelope.get("message_type", "")).startswith(PREFIX):
            return False
        message = SwarmAgentsEnvelopeCodec.decode(envelope)
        if message.receiver != self.local_id:
            raise ValueError("message sent to wrong local agent")
        if message.kind == "flex.reply":
            key = (message.sender, message.correlation_id)
            with self._lock:
                pending = self._pending.get(key)
            if pending is not None:
                event, holder = pending
                holder.append(message)
                event.set()
            return True
        if self.handler is None:
            raise ValueError("no site handler registered at this endpoint")
        response = self.handler.receive(message)
        self.send_envelope(SwarmAgentsEnvelopeCodec.encode(response))
        return True
