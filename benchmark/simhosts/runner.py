"""Run the three-process, paired SwarmFlex transport experiment."""
import argparse
import csv
from contextlib import ExitStack
import hashlib
import json
import multiprocessing
from pathlib import Path
import os
import platform
import random
import socket
import sys
import time
from uuid import uuid4

HERE = Path(__file__).resolve().parent
if not (HERE / "experiment.py").is_file():
    sys.path.insert(0, str(HERE.parent / "host-study"))

import experiment as exp
from compare import read_frame, send_frame

SITES = {"dc-a": "127.0.0.2", "dc-b": "127.0.0.3", "dc-c": "127.0.0.4"}
MODES = ("Direct TCP", "Redis")
SCENARIOS = ("normal", "reserve_drop", "lost_ack")


def new_site(site_id):
    clock = exp.VirtualClock(value_s=0)
    agents = exp.build_lab(clock, exp.InMemoryTransport(), include_backup=True)
    # Reuse the upstream workload factory; retain only this site's private state.
    for agent in agents:
        if agent.site_id != site_id:
            agent.journal.close()
    return next(agent for agent in agents if agent.site_id == site_id), clock


def power(agent):
    return agent.twin.observe(agent.site_id, 600, agent.private_jobs()).power_kw


def worker(site, control, redis_port, namespace):
    with socket.socket() as listener, exp.redis.Redis(port=redis_port) as db:
        listener.bind((SITES[site], 0))
        listener.listen(1)
        db.ping()
        control.send((os.getpid(), listener.getsockname()))
        connection, _ = listener.accept()
        connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with connection, connection.makefile("rb") as stream:
            while (mode := control.recv()) != "quit":
                agent, clock = new_site(site)
                control.send(power(agent))
                try:
                    while True:
                        if mode == "Direct TCP":
                            raw = read_frame(stream)
                            if raw is None:
                                return
                        else:
                            _, raw = db.blpop(namespace + site)
                        if raw == b"end":
                            break
                        message = exp.WireMessage(**json.loads(raw))
                        if message.receiver != site:
                            raise ValueError("worker received another site's message")
                        # Advance the isolated site's deterministic clock on receipt.
                        clock.advance_to(message.sent_at_s)
                        reply = exp.encode(agent.receive(message))
                        if mode == "Direct TCP":
                            send_frame(connection, reply)
                        else:
                            db.rpush(namespace + message.correlation_id, reply)
                    activations = [payload["reservation_id"] for kind, payload
                                   in agent.journal.events() if kind == "activated"]
                    if len(set(activations)) != len(activations) or len(activations) > 1:
                        raise ValueError("duplicate activation")
                    control.send((power(agent), activations))
                finally:
                    agent.journal.close()


class Cluster:
    def __init__(self, db, namespace, resources):
        self.db = db
        self.namespace = namespace
        self.sites = {}
        self.identities = {}
        ctx = multiprocessing.get_context("spawn")
        for site in SITES:
            control, child = ctx.Pipe()
            resources.callback(control.close)
            proc = ctx.Process(target=worker, args=(
                site, child, db.connection_pool.connection_kwargs["port"], namespace))
            proc.start()
            child.close()
            resources.callback(self.stop_worker, proc, control)
            pid, address = self.receive(control)
            if pid != proc.pid:
                raise RuntimeError("site process identity mismatch")
            tcp = resources.enter_context(socket.create_connection(address, timeout=10))
            tcp.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            stream = resources.enter_context(tcp.makefile("rb"))
            self.identities[site] = {"pid": pid, "tcp_address": list(address)}
            self.sites[site] = (control, tcp, stream)
        self.mode = None
        self.half_delay_s = 0

    @staticmethod
    def receive(control):
        if not control.poll(15):
            raise TimeoutError("site did not acknowledge control operation")
        return control.recv()

    @staticmethod
    def stop_worker(proc, control):
        if proc.is_alive():
            try:
                control.send("quit")
            except (BrokenPipeError, OSError):
                pass
            proc.join(2)
        if proc.is_alive():
            proc.terminate()
        proc.join()
        proc.close()

    def reset(self, mode, remote_rtt_ms):
        self.mode = mode
        self.half_delay_s = remote_rtt_ms / 2000
        for control, _, _ in self.sites.values():
            control.send(mode)
        return {site: self.receive(control) for site, (control, _, _) in self.sites.items()}

    def finish(self):
        for site, (_, sock, _) in self.sites.items():
            if self.mode == "Direct TCP":
                send_frame(sock, b"end")
            else:
                self.db.rpush(self.namespace + site, b"end")
        return {site: self.receive(control) for site, (control, _, _) in self.sites.items()}

    def request(self, message):
        delay = self.half_delay_s if message.receiver != "dc-a" else 0
        payload = exp.encode(message)
        if delay:
            time.sleep(delay)
        if self.mode == "Direct TCP":
            _, sock, stream = self.sites[message.receiver]
            send_frame(sock, payload)
            raw = read_frame(stream)
            if raw is None:
                raise ConnectionError("unexpected TCP EOF")
        else:
            self.db.rpush(self.namespace + message.receiver, payload)
            result = self.db.blpop(self.namespace + message.correlation_id, timeout=3)
            if result is None:
                raise TimeoutError("Redis reply did not arrive")
            _, raw = result
        if delay:
            time.sleep(delay)
        response = exp.WireMessage(**json.loads(raw))
        if (response.receiver, response.correlation_id) != (message.sender, message.correlation_id):
            raise ValueError("reply correlation mismatch")
        return response


def trial(cluster, mode, rtt, scenario):
    before = cluster.reset(mode, rtt)
    instrument = exp.Instrument(cluster, scenario)
    clock = exp.VirtualClock(value_s=0)
    coordinator = exp.FederationCoordinator(instrument, clock)
    req = exp.FlexRequest("trial", "feeder-east", 1150, 600, 300, 300)
    begin = time.perf_counter_ns()
    decision = coordinator.negotiate(req, tuple(SITES))
    clock.advance_to(600)
    action = coordinator.activate(decision)
    elapsed_ms = (time.perf_counter_ns() - begin) / 1e6
    after = cluster.finish()
    per_site = {site: before[site] - after[site][0] for site in SITES}
    row = dict(elapsed_ms=elapsed_ms, ack_kw=action.confirmed_activation_kw,
               observed_kw=sum(per_site.values()), attempts=decision.attempts,
               calls=len(instrument.rows), **{site + "_kw": val for site, val in per_site.items()})
    if row["observed_kw"] < row["ack_kw"]:
        raise ValueError("acknowledged reduction exceeded site evidence")
    evidence = (decision, action, per_site, after, [
        (c["site"], c["kind"], c["status"], c["request_bytes"], c["reply_bytes"])
        for c in instrument.rows])
    return row, instrument.rows, evidence


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def run(args):
    rng = random.Random(args.seed)
    profiles = {"loopback": 0.0, "remote_delay": args.rtt_ms}
    rows, calls = [], []
    args.output.mkdir(parents=True, exist_ok=True)
    with exp.server() as db, ExitStack() as resources:
        cluster = Cluster(db, uuid4().hex + ":", resources)
        redis_info = db.info("server")
        redis_connection = db.connection_pool.get_connection()
        try:
            redis_client_nodelay = redis_connection._sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY)
        finally:
            db.connection_pool.release(redis_connection)
        for pair in range(-args.warmups, args.pairs):
            blocks = [(p, s) for p in profiles for s in SCENARIOS]
            rng.shuffle(blocks)
            for profile, scenario in blocks:
                modes = list(MODES)
                rng.shuffle(modes)
                outcomes = []
                for order, mode in enumerate(modes):
                    row, call_rows, evidence = trial(cluster, mode, profiles[profile], scenario)
                    outcomes.append(evidence)
                    if pair >= 0:
                        info = dict(profile=profile, remote_rtt_ms=profiles[profile], pair=pair,
                                    scenario=scenario, transport=mode, order=order)
                        rows.append(info | row)
                        calls.extend(info | dict(call=i + 1) | c for i, c in enumerate(call_rows))
                if outcomes[0] != outcomes[1]:
                    raise ValueError(f"mismatched pair {pair} {profile} {scenario}")
        source_paths = [Path(__file__), Path(exp.__file__), Path(sys.modules["compare"].__file__)]
        source_paths.extend(sorted(HERE.parent.parent.joinpath("src", "swarmflex").rglob("*.py")))
        hashes = {str(p.relative_to(HERE.parent.parent)):
                  hashlib.sha256(p.read_bytes()).hexdigest() for p in source_paths}
        meta = dict(sites=cluster.identities, coordinator_pid=os.getpid(),
                    redis_version=redis_info["redis_version"], redis_pid=redis_info["process_id"],
                    redis_py=exp.redis.__version__, platform=platform.platform(),
                    python=sys.version, seed=args.seed, pairs_per_cell=args.pairs,
                    warmup_pairs_per_cell=args.warmups, profiles_rtt_ms=profiles, rows=len(rows),
                    per_trial_site_state="fresh workload, fresh private in-memory SQLite",
                    timers="coordinator perf_counter_ns; setup and audit excluded",
                    network="one OS, TCP loopback; no physical links or traffic shaping",
                    direct_tcp_nodelay="enabled on both ends", redis_client_tcp_nodelay=redis_client_nodelay,
                    delay="two application sleeps per delivered remote RPC on dc-b/dc-c only",
                    source_sha256=hashes)
    write_csv(args.output / "trials.csv", rows)
    write_csv(args.output / "requests.csv", calls)
    (args.output / "metadata.json").write_text(json.dumps(meta, indent=2) + "\n")
    print(f"Completed {len(rows)} measured trials and {len(calls)} application calls.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pairs", type=int, default=60)
    p.add_argument("--warmups", type=int, default=3)
    p.add_argument("--rtt-ms", type=float, default=4.0)
    p.add_argument("--seed", type=int, default=251)
    p.add_argument("--output", type=Path, default=HERE)
    args = p.parse_args()
    if args.pairs < 1 or args.warmups < 0 or not (0 < args.rtt_ms <= 1000):
        p.error("use positive pairs, nonnegative warmups, and a delay in (0,1000] ms")
    run(args)
