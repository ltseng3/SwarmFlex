"""Matched loopback RPC control using the existing SwarmFlex trial and Redis adapter."""
import csv
import json
import random
import socket
import struct
import threading
import time
from pathlib import Path
from unittest.mock import patch
import experiment as exp

def read_frame(stream):
    header = stream.read(4)
    if not header:
        return None
    size, = struct.unpack("!I", header)
    body = stream.read(size)
    if len(body) != size:
        raise EOFError("partial frame")
    return body

def send_frame(sock, body):
    sock.sendall(struct.pack("!I", len(body)) + body)

class DirectTCP:
    def __init__(self, db):
        self.channels = {}
    def register(self, endpoint, handler):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        def serve():
            with listener:
                peer, _ = listener.accept()
            with peer, peer.makefile("rb") as stream:
                while (body := read_frame(stream)) is not None:
                    msg = exp.WireMessage(**json.loads(body))
                    send_frame(peer, exp.encode(handler.receive(msg)))
        worker = threading.Thread(target=serve)
        worker.start()
        client = socket.create_connection(listener.getsockname(), timeout=4)
        self.channels[endpoint] = client, client.makefile("rb"), worker
    def request(self, msg):
        client, stream, _ = self.channels[msg.receiver]
        send_frame(client, exp.encode(msg))
        reply = exp.WireMessage(**json.loads(read_frame(stream)))
        assert (reply.receiver, reply.correlation_id) == (msg.sender, msg.correlation_id)
        return reply
    def close(self):
        for client, stream, worker in self.channels.values():
            stream.close()
            client.close()
            worker.join(5)
            assert not worker.is_alive()

def run():
    rng = random.Random(251)
    adapters = {"Redis": exp.RedisBus, "Direct TCP": DirectTCP}
    rows = []
    with exp.server() as db:
        for i in range(-3,60):
            scenarios = ["normal", "reserve_drop", "lost_ack"]
            rng.shuffle(scenarios)
            for scenario in scenarios:
                modes = list(adapters)
                rng.shuffle(modes)
                paired = []
                for order, mode in enumerate(modes):
                    with patch.object(exp, "RedisBus", adapters[mode]):
                        row, calls = exp.trial(db,"Redis",scenario)
                    paired.append((row["ack_kw"],row["observed_kw"],row["attempts"],row["calls"],
                                   [(c["kind"],c["status"],c["request_bytes"],c["reply_bytes"]) for c in calls]))
                    if i>=0:
                        rows.append(dict(pair=i,scenario=scenario,transport=mode,order=order,**row))
                assert paired[0] == paired[1]
    with Path(__file__).with_name("matched-trials.csv").open("w") as f:
        writer=csv.DictWriter(f,fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)

if __name__=="__main__":
    run()
