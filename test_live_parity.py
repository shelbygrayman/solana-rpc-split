"""Two independent HTTP fixtures. No external endpoints or credentials needed."""

import json
import os
import subprocess
import sys
import threading
import time
import unittest
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import live_parity as live

KEY = "1" * 32
GENESIS = "GH7ome3EiwEr7tu9JuTh2dpYWBJK3z69Xm1ZE3MEE6JC"
SECRET = "private-test-marker"
NOT_READY = {"code": -32016, "message": SECRET}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(req)
        headers = {}
        status = 200
        body = dict(jsonrpc="2.0", id=req["id"])
        if req["method"] == "getGenesisHash":
            body["result"] = self.server.genesis
        else:
            entry = self.server.queue.pop(0)
            if isinstance(entry, int):
                status = entry
                headers["Location"] = self.server.url + "/redirect"
            elif isinstance(entry, dict):
                body["error"] = entry
            elif isinstance(entry, tuple):
                slot, value = entry
                body["result"] = dict(context=dict(slot=slot), value=value)
            else:
                body = entry
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        try:
            self.wfile.write(raw)
        except OSError:
            pass


@contextmanager
def providers():
    servers = []
    try:
        for _ in range(2):
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            server.genesis = GENESIS
            server.url = f"http://127.0.0.1:{server.server_port}/rpc?key={SECRET}"
            server.queue, server.calls = [], []
            thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            servers.append(server)
        yield servers
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()


def run_cli(servers, *args):
    env = dict(os.environ, REFERENCE_RPC=servers[0].url, CANDIDATE_RPC=servers[1].url)
    return subprocess.run([sys.executable, str(Path(live.__file__)), *args],
                          capture_output=True, text=True, env=env, timeout=10)


class LiveTests(unittest.TestCase):
    def setUp(self):
        pair = providers()
        self.left, self.right = pair.__enter__()
        self.addCleanup(pair.__exit__, None, None, None)
        self.servers = (self.left, self.right)
        self.urls = [live.endpoint(s.url) for s in self.servers]

    def balance(self, before, after, **kwargs):
        self.left.queue, self.right.queue = before, after
        with patch.object(live.time, "sleep"):
            return live.compare(self.urls, [KEY], "getBalance", **kwargs)

    def test_only_lagging_side_retries(self):
        r = self.balance([(8, 7)], [(7, 0), (8, 7)])
        self.assertEqual(r["counts"], {"match": 1})
        self.assertEqual(r["slots"], [[8, 7], [8, 8]])
        self.assertEqual(len(self.left.calls), 2)
        self.assertEqual(self.right.calls[-1]["params"][1],
                         {"commitment": "finalized", "minContextSlot": 8})

    def test_overshoot_switches_sides(self):
        r = self.balance([(7, 4), (9, 8)], [(8, 7), (9, 0)])
        self.assertEqual(r["slots"], [[7, 8], [9, 8], [9, 9]])
        self.assertEqual(r["counts"], {"zero_balance": 1})
        self.assertEqual(self.right.calls[-1]["params"][1]["minContextSlot"], 9)

    def test_floor_not_ready(self):
        r = self.balance([(8, 7)], [(7, 0), NOT_READY, (8, 8)])
        self.assertEqual(r["counts"], {"balance_changed": 1})

    def test_floor_ignored(self):
        with self.assertRaisesRegex(live.Unresolved, "below minContextSlot"):
            self.balance([(8, 7)], [(6, 0), (7, 0)])

    def test_exhaustion(self):
        r = self.balance([(8, 1)], [(7, 0), NOT_READY], retries=1)
        self.assertEqual(r["counts"], {"slot_skew": 1})
        self.assertFalse(r["findings"])
        self.assertEqual(live.parity.status(r), 3)

    def test_genesis_guard(self):
        for bad in (KEY, None, "invalid"):
            self.right.genesis = bad
            with self.assertRaises(live.Unresolved):
                self.balance([], [])
        for server in self.servers:
            self.assertTrue(all(r["method"] == "getGenesisHash" for r in server.calls))

    def test_http_and_rpc_errors(self):
        for error in [302, 429, 503, {"code": -1, "message": SECRET}, b"bad json",
                      b"x" * (live.MAX_BODY + 1), b'{"id":2,"id":2}',
                      b'{"id":1,"jsonrpc":"2.0","result":{"value":9,"context":{"slot":8}}}',
                      (8, -1), (True, 0)]:
            with self.subTest(error=str(error)[:12]):
                self.right.calls.clear()
                with self.assertRaises(live.Unresolved) as exc:
                    self.balance([(8, 9)], [error])
                self.assertNotIn(SECRET, str(exc.exception))
                self.assertEqual(len(self.right.calls), 2)

    def test_timeout(self):
        with patch.object(live, "post", side_effect=TimeoutError(SECRET)):
            with self.assertRaisesRegex(live.Unresolved, "reference getGenesisHash: timeout"):
                self.balance([], [])

    def test_input_before_network(self):
        for raw in ["", "http://example.org", "https://user:p@host", "https://host/#x",
                    "https://host:99999", "https://host/a b", "http://127.0.0.1.example.org"]:
            with self.assertRaises(live.parity.Invalid):
                live.endpoint(raw)
        for keys in [[], [KEY] * 101, ["0" * 32], [KEY + "1"], ["abc"]]:
            with self.assertRaises(live.parity.Invalid):
                live.compare(self.urls, keys)
        with self.assertRaises(live.parity.Invalid):
            live.compare(self.urls[:1]*2, [KEY])
        with self.assertRaises(live.parity.Invalid):
            live.compare(self.urls, [KEY], "sendTransaction")
        self.assertFalse(self.left.calls or self.right.calls)

    def test_single_account(self):
        self.left.queue = [(5, None)]
        self.right.queue = [(5, {"lamports": 0})]
        r = live.compare(self.urls, [KEY], "getAccountInfo")
        self.assertEqual(r["counts"], {"new_account": 1})

    def test_cli(self):
        self.left.queue = [(5, [{"lamports": 2**64-1}, {"lamports": 7}])]
        self.right.queue = [(5, [{"lamports": 2**64-1}, None])]
        result = run_cli(self.servers, KEY, GENESIS, "--json")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)["findings"],
                         [{"key": 2, "code": "missing_account"}])
        self.assertNotIn(KEY, result.stdout + result.stderr)
        self.assertNotIn(SECRET, result.stdout + result.stderr)
        self.assertEqual(self.left.calls, self.right.calls)
        self.assertEqual(self.left.calls[1]["params"][1]["dataSlice"], {"offset": 0, "length": 0})

    def test_cli_status(self):
        for data, rc in [((1, 9), 0), ((2, 0), 3), (429, 3)]:
            self.left.queue, self.right.queue = [(1, 9)], [data]
            proc = run_cli(self.servers, KEY, "--method", "getBalance", "--retries", "0")
            self.assertEqual(proc.returncode, rc)
            self.assertNotIn(SECRET, proc.stderr + proc.stdout)
        self.assertEqual(run_cli(self.servers, "invalid").returncode, 2)


def benchmark():
    # Six deterministic paths, each covering 100 distinct public key positions.
    # 31 zero bytes followed by a value between 1 and 100.
    digits = live.ALPHABET
    keys = ["1" * 31 + (digits[i // 58] if i >= 58 else "") + digits[i % 58]
            for i in range(1, 101)]
    assert len(set(keys)) == 100 and all(map(live.base58_32, keys))
    full = [{"lamports": i + 1} for i in range(100)]
    missing = [None] * 100
    scenarios = [
        ([(9, full)], [(9, full)], "match"),
        ([(9, full)], [(9, missing)], "missing_account"),
        ([(9, full)], [(8, missing), (9, full)], "match"),
        ([(9, full)], [(8, full), (9, missing)], "missing_account"),
        ([(8, full), (10, full)], [(9, missing), (10, full)], "match"),
        ([(9, full)], [(8, missing), NOT_READY, NOT_READY], "slot_skew"),
    ]
    initial, final = Counter(), Counter()
    with providers() as servers, patch.object(live.time, "sleep"):
        urls = [live.endpoint(s.url) for s in servers]
        start = time.perf_counter()
        for left, right, expected in scenarios * 20:
            servers[0].queue, servers[1].queue = list(left), list(right)
            report = live.compare(urls, keys)
            if report["counts"] != {expected: 100} or any(s.queue for s in servers):
                raise AssertionError(report)
            initial["slot_skew" if left[0][0] != right[0][0] else expected] += 100
            final.update(report["counts"])
        elapsed = time.perf_counter() - start
        print("First pair:", dict(initial))
        print("With retries:", dict(final))
        print(f"{sum(len(s.calls) for s in servers)} loopback POSTs in {elapsed:.3f}s")


if __name__ == "__main__":
    if sys.argv[1:] == ["--bench"]:
        benchmark()
    else:
        unittest.main()
