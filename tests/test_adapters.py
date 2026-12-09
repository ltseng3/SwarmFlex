import json
import threading
from dataclasses import asdict
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from swarmflex.adapters.opendt import OpenDTObservationAdapter
from swarmflex.adapters.power import SupervisorySafetyGate
from swarmflex.adapters.rtds import EmulatedRTDSGateway
from swarmflex.adapters.swarmagents import SwarmAgentsEnvelopeCodec
from swarmflex.adapters.toy_dc import ToyDatacenterSimulator
from swarmflex.contracts import WireMessage
from swarmflex.ports import CapabilityUnavailable, LocalJob, PowerMeasurement, ScheduleChange


def test_toy_scenarios_are_pure_and_validate_job_rights():
    twin = ToyDatacenterSimulator(idle_kw=100)
    jobs = [LocalJob("one", 600, 500, 200, 1100), LocalJob("fixed", 600, 500, 200, 600, False)]
    before = twin.observe("dc", 600, jobs).power_kw
    after = twin.evaluate("dc", 600, jobs, ScheduleChange({"one": 900})).power_kw
    assert (before, after) == (500, 300)
    assert jobs[0].start_s == 600
    with pytest.raises(ValueError):
        twin.evaluate("dc", 600, jobs, ScheduleChange({"fixed": 900}))


def test_swarmagents_proto_envelope_roundtrip_and_tamper_rejection():
    orig = WireMessage("flex.query", "grid", "dc-a", "id-1", 1, {"r": 7})
    encoded = SwarmAgentsEnvelopeCodec.encode(orig)
    assert encoded["message_type"] == "swarmflex.v2.flex.query"
    assert SwarmAgentsEnvelopeCodec.decode(encoded) == orig
    encoded["sender_id"] = "forged"
    with pytest.raises(ValueError):
        SwarmAgentsEnvelopeCodec.decode(encoded)
    with pytest.raises(ValueError):
        WireMessage("flex.query", "a", "b", "id", 0, {}, schema_version=1)


def test_rtds_read_only_ingest_stale_and_out_of_order_detection():
    gateway = EmulatedRTDSGateway("feeder-east")
    first = PowerMeasurement("feeder-east", 12, 1.01, 600, "valid", "rtds-emulator")
    gateway.ingest(first)
    assert gateway.latest("feeder-east", 13) == first
    with pytest.raises(ValueError):
        gateway.ingest(first)
    with pytest.raises(CapabilityUnavailable):
        gateway.request_setpoint("feeder-east", 100, 13)
    gate = SupervisorySafetyGate(max_telemetry_age_s=5)
    gate.validate(first, 100, at_s=14)
    with pytest.raises(PermissionError):
        gate.validate(first, 100, at_s=19)


def test_opendt_reads_actual_documented_api_but_rejects_fine_grained_controls():
    class Endpoint(BaseHTTPRequestHandler):
        def do_GET(self):
            if not self.path.startswith("/api/power?"):
                self.send_error(404)
                return
            response = {"data": [
                {"timestamp": "2026-11-21T12:00:00Z", "simulated_power": 2300000.0,
                 "actual_power": 2310000.0}
            ], "metadata": {}}
            body = json.dumps(response).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Endpoint)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        adapter = OpenDTObservationAdapter(
            f"http://127.0.0.1:{server.server_port}",
            epoch_utc=datetime(2026, 11, 21, 12, 0, tzinfo=UTC),
            max_staleness_s=120,
        )
        assert adapter.observe("dc-a", 60, []).power_kw == 2300
        with pytest.raises(CapabilityUnavailable):
            adapter.evaluate("dc-a", 60, [], ScheduleChange({"x": 70}))
        with pytest.raises(CapabilityUnavailable):
            adapter.observe("dc-a", 121, [])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_swarmagents_bridge_request_reply_with_stock_observer_payload_shape():
    from swarmflex.adapters.swarmagents import SwarmAgentsMessageBridge
    from swarmflex.clock import VirtualClock
    from swarmflex.demo import build_lab
    from swarmflex.transport import InMemoryTransport
    from swarmflex.contracts import FlexRequest
    from dataclasses import asdict

    clock = VirtualClock()
    transport = InMemoryTransport()
    site = build_lab(clock, transport, False)[0]
    bridges = {}

    def sender(envelope):
        # Mimic ConsensusServiceServicer: request.payload becomes json.loads(...)
        incoming = dict(envelope)
        incoming["payload"] = json.loads(incoming["payload"])
        bridges[incoming["receiver_id"]].on_message(incoming)

    bridges["grid"] = SwarmAgentsMessageBridge("grid", sender)
    bridges["dc-a"] = SwarmAgentsMessageBridge("dc-a", sender, handler=site)
    req = FlexRequest("evt", "feeder-east", 400, 600, 300, 300)
    msg = WireMessage("flex.query", "grid", "dc-a", "ref-1", 0, {"request": asdict(req)})
    reply = bridges["grid"].request(msg)
    assert reply.payload["offer"]["capacity_kw"] == 800
    assert bridges["grid"].on_message({"message_type": "unrelated"}) is False


def test_opendt_adapter_does_not_claim_counterfactual_support_without_scenario_runner():
    from datetime import UTC, datetime
    from swarmflex.clock import VirtualClock
    from swarmflex.contracts import FlexRequest
    from swarmflex.journal import SiteJournal
    from swarmflex.local import SiteAgent

    adapter = OpenDTObservationAdapter("http://127.0.0.1:3001", datetime(2026, 11, 21, tzinfo=UTC))
    assert adapter.capabilities() == frozenset({"observe"})
    assert "counterfactual" not in adapter.capabilities()
    site = SiteAgent(
        "dc-a", "feeder-east", [LocalJob("job", 600, 600, 400, 900)],
        adapter, VirtualClock(), journal=SiteJournal(),
    )
    req = FlexRequest("req", "feeder-east", 300, 600, 300, 300)
    msg = WireMessage("flex.query", "grid", "dc-a", "q", 0, {"request": asdict(req)})
    assert site.receive(msg).payload["offer"]["capacity_kw"] == 0
