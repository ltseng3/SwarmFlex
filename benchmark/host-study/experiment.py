"""Run with SwarmFlex src on PYTHONPATH and REDIS_SERVER pointing at redis-server."""
import csv
import json
import os
import random
import socket
import shutil
import subprocess
import tempfile
import threading
import time
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

import redis
from swarmflex.clock import VirtualClock
from swarmflex.contracts import FlexRequest, WireMessage
from swarmflex.demo import build_lab
from swarmflex.federation import FederationCoordinator
from swarmflex.transport import InMemoryTransport, TransportUnavailable

OUT = Path(__file__).resolve().parent / "data"


def csv_file(name, rows):
    with (OUT / name).open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


@contextmanager
def server():
    with tempfile.TemporaryDirectory() as folder:
        with socket.socket() as allocation:
            allocation.bind(("127.0.0.1", 0))
            port = allocation.getsockname()[1]
        binary = os.environ.get("REDIS_SERVER") or shutil.which("redis-server")
        proc = subprocess.Popen([binary, "--bind", "127.0.0.1", "--port", str(port),
                                 "--save", "", "--appendonly", "no", "--dir", folder],
                                stdout=subprocess.DEVNULL)
        db = redis.Redis(host="127.0.0.1", port=port, socket_timeout=4)
        try:
            for _ in range(200):
                if proc.poll() is not None:
                    raise RuntimeError("Redis startup failed")
                try:
                    if db.ping():
                        break
                except redis.ConnectionError:
                    pass
                time.sleep(.01)
            yield db
        finally:
            proc.terminate()
            proc.wait(timeout=5)
            db.close()


def encode(message):
    return json.dumps(asdict(message), separators=(",", ":")).encode()


class RedisBus:
    """One FIFO per site, one correlation-specific reply list, isolated trial namespace."""
    def __init__(self, db):
        self.db = db
        self.prefix = uuid4().hex + ":"
        self.threads = {}

    def register(self, endpoint, handler):
        key = self.prefix + endpoint

        def serve():
            while True:
                _, payload = self.db.blpop(key)
                if payload == b"stop":
                    break
                message = WireMessage(**json.loads(payload))
                response = handler.receive(message)
                self.db.rpush(self.prefix + message.correlation_id, encode(response))

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.threads[key] = thread

    def request(self, message):
        self.db.rpush(self.prefix + message.receiver, encode(message))
        reply = self.db.blpop(self.prefix + message.correlation_id, timeout=2)
        if reply is None:
            raise TransportUnavailable("reply timeout")
        response = WireMessage(**json.loads(reply[1]))
        if response.receiver != message.sender or response.correlation_id != message.correlation_id:
            raise ValueError("reply mismatch")
        return response

    def close(self):
        for key, thread in self.threads.items():
            self.db.rpush(key, b"stop")
            thread.join(3)
            assert not thread.is_alive()


class Instrument:
    def __init__(self, bus, scenario):
        self.bus = bus
        self.scenario = scenario
        self.injected = False
        self.rows = []

    def request(self, msg):
        request_bytes = len(encode(msg))
        response_bytes = 0
        status = "ok"
        start = time.perf_counter_ns()
        try:
            if self.scenario == "delay":
                time.sleep(.001)
            if not self.injected and msg.receiver == "dc-b":
                if (self.scenario, msg.kind) in {("reserve_drop", "flex.reserve"),
                                                 ("activation_drop", "flex.activate")}:
                    self.injected = True
                    request_bytes = 0
                    status = "request_dropped"
                    raise TransportUnavailable(status)
            reply = self.bus.request(msg)
            response_bytes = len(encode(reply))
            if self.scenario == "lost_ack" and msg.receiver == "dc-b" and msg.kind == "flex.activate":
                status = "reply_hidden_after_execution"
                raise TransportUnavailable(status)
            return reply
        finally:
            self.rows.append(dict(site=msg.receiver, kind=msg.kind, status=status,
                                  request_bytes=request_bytes, reply_bytes=response_bytes,
                                  elapsed_ms=(time.perf_counter_ns()-start)/1e6))


def trial(db, mode, scenario):
    clock = VirtualClock(value_s=0)
    bus = RedisBus(db) if mode == "Redis" else InMemoryTransport()
    agents = build_lab(clock, bus, include_backup=True)
    instrument = Instrument(bus, scenario)
    coordinator = FederationCoordinator(instrument, clock)
    req = FlexRequest("trial", "feeder-east", 1150, 600, 300, 300)
    def power():
        return sum(a.twin.observe(a.site_id, 600, a.private_jobs()).power_kw for a in agents)
    initial = power()
    try:
        start = time.perf_counter_ns()
        decision = coordinator.negotiate(req, tuple(a.site_id for a in agents))
        clock.advance_to(600)
        activation = coordinator.activate(decision)
        elapsed = (time.perf_counter_ns()-start)/1e6
        reduction = initial-power()
        for agent in agents:
            ids = [v["reservation_id"] for k,v in agent.journal.events() if k=="activated"]
            assert len(set(ids)) == len(ids) <= 1
        assert reduction >= activation.confirmed_activation_kw
        return dict(elapsed_ms=elapsed, ack_kw=activation.confirmed_activation_kw,
                    observed_kw=reduction, attempts=decision.attempts,
                    calls=len(instrument.rows)), instrument.rows
    finally:
        if isinstance(bus, RedisBus):
            bus.close()


def main():
    rng = random.Random(471)
    trials, requests = [], []
    with server() as db:
        (OUT/"redis-version.txt").write_text(db.info("server")["redis_version"]+"\n")
        scenarios = ["normal","delay","reserve_drop","activation_drop","lost_ack"]
        for repeat in range(-1,30):
            rng.shuffle(scenarios)
            for scenario in scenarios:
                modes = ["Redis", "In-process"]
                rng.shuffle(modes)
                for mode in modes:
                    row, calls = trial(db,mode,scenario)
                    if repeat >= 0:
                        meta = dict(repeat=repeat,transport=mode,scenario=scenario)
                        trials.append(meta|row)
                        requests.extend(meta|c for c in calls)
    csv_file("trials.csv",trials)
    csv_file("requests.csv",requests)


if __name__ == "__main__":
    main()
