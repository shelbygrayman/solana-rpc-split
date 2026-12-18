"""Run with python3 -m unittest or use --bench for a synthetic replay."""
import io
import json
import statistics
import subprocess
import sys
import time
import unittest
from collections import Counter
from pathlib import Path

import account_parity as parity


def rpc(**fields):
    return dict(jsonrpc="2.0", id=1, **fields)


def call(method="getBalance", keys="wallet", **config):
    return rpc(method=method, params=[keys, config])


def reply(value, slot=100):
    return rpc(result=dict(context=dict(slot=slot), value=value))


def error():
    return rpc(error=dict(code=-32005, message="private diagnostic"))


def account(n):
    return None if n is None else dict(lamports=n)


def line(*triple):
    return (json.dumps(dict(zip(parity.SOURCES, triple))) + "\n").encode()


def check(*triple):
    return parity.replay([io.BytesIO(line(*triple))])


def command(data, *args):
    path = Path(__file__).with_name("account_parity.py")
    return subprocess.run([sys.executable, str(path), "-", *args],
                          input=data, capture_output=True)


# Independent expectations for a positive reference, empty reference, partial
# account index and controls. Each cycle includes two non-comparable changes.
CASES = [
    ("getBalance", 7, 0, 0, "zero_balance"),
    ("getBalance", 0, 0, 0, "match"),
    ("getBalance", 2**63, 2**63 + 1, 0, "balance_changed"),
    ("getBalance", 7, 0, -1, "slot_skew"),
    ("getAccountInfo", 7, None, 0, "missing_account"),
    ("getAccountInfo", None, None, 0, "match"),
    ("getAccountInfo", None, 0, 0, "new_account"),
    ("getAccountInfo", 0, 0, 0, "match"),
    ("getMultipleAccounts", 9, None, 1, "slot_skew"),
    ("getMultipleAccounts", 9, None, 0, "missing_account"),
    ("getMultipleAccounts", 9, 9, 0, "match"),
    ("getMultipleAccounts", None, None, 0, "match"),
]


def fixture(repeats):
    data = bytearray()
    truth = Counter()
    naive = 0
    for slot in range(100, 100 + repeats):
        for method, old, new, delta, code in CASES:
            key = "wallet"
            if method != "getBalance":
                old, new = account(old), account(new)
            if method == "getMultipleAccounts":
                old, new, key = [old], [new], [key]
            naive += old != new
            truth[code] += 1
            data.extend(line(call(method, key), reply(old, slot), reply(new, slot + delta)))
    return bytes(data), truth, naive


def benchmark():
    data, truth, naive = fixture(1000)
    timings = []
    for _ in range(8):
        start = time.perf_counter()
        report = parity.replay([io.BytesIO(data)])
        timings.append(time.perf_counter() - start)
        if report["counts"] != truth:
            raise AssertionError(report)
    median = statistics.median(timings[1:])
    print(json.dumps(report["counts"], sort_keys=True))
    print(f"Raw value mismatches: {naive}")
    print(f"{report['keys']} keys in {median:.4f}s ({report['keys']/median:,.0f} keys/s)")


class AccountParityTests(unittest.TestCase):
    def test_documented_shapes(self):
        # Numeric fields and response shapes from Solana's three RPC examples.
        # Addresses are labels. Gathered into one batch for offline replay.
        a = dict(data=["", "base64"], executable=False, lamports=88849814690250,
                 owner="11111111111111111111111111111111", rentEpoch=2**64 - 1, space=0)
        b = dict(a, lamports=998763433, owner="B")
        queries = [call(), dict(call("getAccountInfo"), id=2),
                   dict(call("getMultipleAccounts", ["A", "B"]), id=3)]
        values = [reply(0, 1), dict(reply(a, 341197053), id=2),
                  dict(reply([a, b], 341197247), id=3)]
        for item in values:
            item["result"]["context"]["apiVersion"] = "4.3.2"
        self.assertEqual(check(queries, values, values[::-1])["counts"], {"match": 4})

    def test_each_missing_position_at_capacity(self):
        query = call("getMultipleAccounts", [str(i) for i in range(100)])
        base = [account(i) for i in range(100)]
        for pos in range(100):
            candidate = base.copy()
            candidate[pos] = None
            report = check(query, reply(base), reply(candidate))
            self.assertEqual(report["counts"], {"match": 99, "missing_account": 1})
            self.assertEqual(report["first"]["missing_account"]["key"], pos + 1)

    def test_every_pair_of_reply_permutations(self):
        from itertools import permutations
        queries = [dict(call(), id=i) for i in range(4)]
        values = [dict(reply(i), id=i) for i in range(4)]
        changed = [*values[:3], dict(reply(0), id=3)]
        for left in permutations(values):
            for right in permutations(changed):
                result = check(queries, left, right)
                self.assertEqual(result["counts"], {"match": 3, "zero_balance": 1})
                self.assertEqual(result["first"]["zero_balance"]["call"], 4)

    def test_each_label(self):
        for row in CASES:
            with self.subTest(row=row):
                method, old, new, delta, code = row
                multi = method == "getMultipleAccounts"
                def value(n):
                    if multi:
                        return [account(n)]
                    return n if method == "getBalance" else account(n)
                query = call(method, ["A"] if multi else "A")
                report = check(query, reply(value(old)), reply(value(new), 100 + delta))
                self.assertEqual(report["counts"], {code: 1})

    def test_three_streams_reordered_string_and_integer_ids(self):
        calls = [call(), dict(call("getAccountInfo"), id="1")]
        before = [dict(reply(account(5)), id="1"), reply(7)]
        after = [reply(7), dict(reply(None), id="1")]
        streams = [io.BytesIO(json.dumps(x).encode()) for x in (calls, before, after)]
        report = parity.replay(streams)
        self.assertEqual(report["counts"], {"match": 1, "missing_account": 1})
        self.assertEqual(report["first"]["missing_account"]["call"], 2)

    def test_multi_positions_and_null_vs_zero(self):
        query = call("getMultipleAccounts", ["A", "B", "C", "D"])
        report = check(query, reply([None, account(0), account(2), account(3)]),
                       reply([None, None, account(0), account(4)]))
        self.assertEqual(report["first"]["missing_account"]["key"], 2)
        self.assertEqual(report["first"]["zero_balance"]["key"], 3)
        self.assertEqual(report["first"]["balance_changed"]["key"], 4)

    def test_commitment_and_slot(self):
        for level in ("processed", "confirmed"):
            report = check(call(commitment=level), reply(9), reply(0))
            self.assertEqual(report["counts"], {"unfinalized": 1})
            self.assertEqual(parity.status(report), 3)
        self.assertIn("below_min_slot", check(call(minContextSlot=101), reply(1), reply(1))["counts"])
        self.assertEqual(parity.status(check(call(minContextSlot=100), reply(1), reply(1))), 0)

    def test_error_outcomes(self):
        for a, b, code in [(error(), reply(0), "reference_error"),
                           (reply(0), error(), "candidate_error"), (error(), error(), "both_error")]:
            report = check(call(), a, b)
            self.assertEqual(report["counts"], {code: 1})
            self.assertNotIn("private", str(report))

    def test_invalid_exchanges(self):
        for triple in [
            (call("getSlot"), reply(1), reply(1)),
            (call(), reply(1), dict(reply(1), id="1")),
            (call(), reply(1), dict(reply(1), id=True)),
            ([call()], [reply(1)], [reply(1), reply(1)]),
            ([call()], [reply(1)], reply(1)),
            ([], [], []),
            (call(), reply(1), dict(reply(1), error={})),
            (call(), reply(1), rpc(result={"context": {"slot": 100}})),
            (call("getAccountInfo"), reply(None), reply({})),
            (call("getMultipleAccounts", ["A", "B"]), reply([None]), reply([None])),
            (call("getMultipleAccounts", ["A"] * 101), reply([None]*101), reply([None]*101)),
            (call(commitment="recent"), reply(1), reply(1)),
        ]:
            with self.subTest(triple=triple), self.assertRaises(parity.Invalid):
                check(*triple)

    def test_integer_bounds(self):
        for n in (-1, True, 1.5, 2**64, None, "9"):
            for result in (reply(n), reply(1, n)):
                with self.assertRaises(parity.Invalid):
                    check(call(), reply(1), result)
        self.assertIn("match", check(call(), reply(2**64-1), reply(2**64-1))["counts"])

    def test_bad_streams(self):
        for raw in (b"", b"\xff", b"\n", b'{"x":0,"x":1}', b"NaN", b"x" * (parity.LIMIT+1)):
            with self.assertRaises(parity.Invalid):
                parity.replay([io.BytesIO(raw)])
        with self.assertRaisesRegex(parity.Invalid, "lengths differ"):
            parity.replay([io.BytesIO(b"{}"), io.BytesIO(), io.BytesIO()])

    def test_exit_codes_and_redaction(self):
        good = line(call(), reply(0), reply(0))
        skew = line(call(), reply(9), reply(0, 99))
        diff = line(call(), reply(9), reply(0))
        for data, expected in [(good, 0), (skew, 3), (diff + skew, 1), (diff + b"wallet", 2)]:
            result = command(data, "--json")
            self.assertEqual(result.returncode, expected)
            self.assertNotIn(b"wallet", result.stdout + result.stderr)
            if expected == 2:
                self.assertEqual(result.stdout, b"")
                self.assertIn(b"line 2", result.stderr)
            else:
                self.assertEqual(json.loads(result.stdout)["keys"], data.count(b"\n"))

    def test_benchmark_fixture(self):
        payload, truth, naive = fixture(2)
        self.assertEqual(naive, 14)
        self.assertEqual(parity.replay([io.BytesIO(payload)])["counts"], truth)


if __name__ == "__main__":
    if sys.argv[1:] == ["--bench"]:
        benchmark()
    else:
        unittest.main()
