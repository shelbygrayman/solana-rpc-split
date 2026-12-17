"""Run tests with python -m unittest and replay the benchmark with python test_split.py --bench."""
import hashlib
import io
import itertools
import json
import platform
import statistics
import subprocess
import sys
import time
import unittest
from collections import Counter
from pathlib import Path

import rpc_split as rpc

# Frozen extraction of the Foundation's December 2026 "Where Each Method Goes".
# A = Agave, C = Cloudbreak, S = Superbank. Kept independent of the CLI map.
REFERENCE = dict(row.split() for row in """
getAccountInfo C
getAgGenesisCert A
getBalance C
getBlock S
getBlockCommitment A
getBlockHeight S
getBlockProduction A
getBlockTime S
getBlocks S
getBlocksWithLimit S
getClusterNodes A
getEpochInfo A
getEpochSchedule S
getFeeForMessage A
getFirstAvailableBlock S
getGenesisHash C
getHealth CS
getHighestSnapshotSlot A
getIdentity A
getInflationGovernor A
getInflationRate A
getInflationReward S
getLargestAccounts C
getLatestBlockhash S
getLeaderSchedule A
getMaxRetransmitSlot A
getMaxShredInsertSlot A
getMinimumBalanceForRentExemption A
getMultipleAccounts C
getProgramAccounts C
getRecentPerformanceSamples A
getRecentPrioritizationFees A
getSignatureStatuses S
getSignaturesForAddress S
getSlot CS
getSlotLeader A
getSlotLeaders A
getStakeMinimumDelegation A
getSupply C
getTokenAccountBalance C
getTokenAccountsByDelegate C
getTokenAccountsByOwner C
getTokenLargestAccounts C
getTokenSupply C
getTransaction S
getTransactionCount S
getVatActiveSetRankMap A
getVersion C
getVoteAccounts C
isBlockhashValid S
minimumLedgerSlot S
requestAirdrop A
sendTransaction A
simulateTransaction A
""".strip().splitlines())
ROOT = Path(__file__).resolve().parent


def call(method, params=None, index=1):
    return dict(jsonrpc="2.0", method=method, params=params or [], id=index)


def capture(*records):
    return b"".join((json.dumps(r, separators=(",", ":")) + "\n").encode() for r in records)


def inspect(*records, services=rpc.SERVICES):
    return rpc.audit(io.BytesIO(capture(*records)), services)


def pair_check():
    """Compare fixed first-eligible assignment with common-backend detection."""
    result = Counter()
    for x, y in itertools.product(REFERENCE, repeat=2):
        expected = set(REFERENCE[x]).isdisjoint(REFERENCE[y])
        greedy = REFERENCE[x][0] != REFERENCE[y][0]
        report = inspect([call(x), call(y, index=2)])
        decision = "split" in report["totals"]
        result["pairs"] += 1
        result["required_splits"] += int(expected)
        for name, actual in (("fixed", greedy), ("audit", decision)):
            result[name + "_extra"] += int(actual and not expected)
            result[name + "_missed"] += int(expected and not actual)
    return dict(result)


class SplitTests(unittest.TestCase):
    def test_reference(self):
        self.assertEqual(len(REFERENCE), 54)
        self.assertEqual({k: "".join(s[0].upper() for s in v)
                          for k, v in rpc.ROUTES.items()}, REFERENCE)

    def test_all_pairs(self):
        stats = pair_check()
        self.assertEqual(stats["pairs"], 2916)
        self.assertEqual(stats["audit_extra"] + stats["audit_missed"], 0)

    def test_every_service_subset(self):
        for n in (1, 2, 3):
            for services in itertools.combinations(rpc.SERVICES, n):
                enabled = {x[0].upper() for x in services}
                for m, options in REFERENCE.items():
                    result = inspect(call(m), services=services)
                    self.assertEqual("missing" in result["totals"], enabled.isdisjoint(options))
                    self.assertEqual(bool(result["minimum_service_sets"]), not enabled.isdisjoint(options))

    def test_all_methods(self):
        report = inspect(*(call(m) for m in REFERENCE))
        self.assertEqual((report["planned_moves"], report["scan_calls"]), (31, 6))
        self.assertEqual(report["minimum_service_sets"], [list(rpc.SERVICES)])

    def test_wallet(self):
        with (ROOT / "wallet.jsonl").open("rb") as stream:
            report = rpc.audit(stream)
        self.assertEqual((report["calls"], report["planned_moves"]), (6, 5))
        self.assertEqual(report["totals"], dict(split=1, index=1, status=1,
                                                program=1, lag=1, processed=1))

    def test_shared(self):
        report = inspect([call("getSlot"), call("getHealth", index=2)])
        self.assertEqual(report["minimum_service_sets"], [["cloudbreak"], ["superbank"]])
        self.assertNotIn("split", report["totals"])

    def test_triple(self):
        result = inspect([call("getSlot"), call("getBalance", index=2), call("getBlock", index=3)])
        self.assertEqual(result["minimum_service_sets"], [["cloudbreak", "superbank"]])
        self.assertEqual(result["totals"]["split"], 1)

    def test_unavailable(self):
        report = inspect([call("getSlot"), call("sendTransaction", index=2)], services=["agave"])
        self.assertEqual(report["totals"], {"missing": 1})
        self.assertEqual(report["minimum_service_sets"], [])

    def test_recent_status(self):
        m = "getSignatureStatuses"
        older = call(m, [["redacted"], {"searchTransactionHistory": True}])
        recent = call(m, [["redacted"], {"searchTransactionHistory": False}])
        self.assertEqual(inspect(older, recent, call(m))["totals"], {"status": 2})

    def test_module(self):
        row = inspect(call("getTokenLargestAccounts"))["methods"]["getTokenLargestAccounts"]
        self.assertEqual(row["module"], "token-largest-accounts")

    def test_no_nested_commitment(self):
        params = [{"filter": {"commitment": "processed"}}]
        self.assertNotIn("processed", inspect(call("getBlock", params))["totals"])

    def test_no_agave_warning(self):
        self.assertFalse(inspect(call("simulateTransaction", ["tx", {"commitment": "processed"}]))["totals"])

    def test_first_evidence(self):
        result = inspect(call("getBlock"), [call("getBlock"), call("getHealth", index=2)], call("getHealth"))
        f = result["findings"][0]
        self.assertEqual((f["line"], f["item"], f["count"]), (2, 2, 2))

    def test_redaction(self):
        data = inspect(call("SECRET_METHOD"), call("sendTransaction", ["SECRET"], "SECRET_ID"))
        self.assertNotIn("SECRET", json.dumps(data))
        self.assertEqual(data["totals"], {"unknown": 1})
        self.assertEqual(data["minimum_service_sets"], [])

    def test_invalid(self):
        for raw in (b"", b"[]", b"5", b"[null]", b"{}",
                    b'{"jsonrpc":"2.0","method":"getSlot","method":"getBlock"}',
                    b"NaN", b"\xff", capture(call("getBlock", {"foo": 2})),
                    capture(dict(call("getSlot"), result=12)), b" " * (rpc.LIMIT + 1)):
            with self.subTest(size=len(raw)), self.assertRaises(rpc.CaptureError):
                rpc.audit(io.BytesIO(raw))

    def test_cli(self):
        for raw, args, code in [
            (capture(call("getSlot")), [], 0),
            (capture(call("getBalance")), ["--services", "agave"], 1),
            (capture(call("SECRET")), [], 1),
            (capture(call("getHealth")), ["--fail-on", "lag"], 1),
            (capture(call("getHealth")), ["--fail-on", "none"], 0),
            (capture(call("getHealth")) + b"SECRET", [], 2),
        ]:
            p = subprocess.run([sys.executable, str(ROOT / "rpc_split.py"), "--json", *args],
                               input=raw, capture_output=True)
            self.assertEqual(p.returncode, code)
            self.assertNotIn(b"SECRET", p.stderr + p.stdout)
            if code == 2:
                self.assertFalse(p.stdout)
            else:
                self.assertEqual(json.loads(p.stdout)["calls"], 1)


def benchmark():
    stats = pair_check()
    if stats["audit_missed"] or stats["audit_extra"]:
        raise RuntimeError("pair check failed")
    # Repeat a mixed synthetic wallet flow. No RPC transport or disk I/O is timed.
    unit = (ROOT / "wallet.jsonl").read_bytes().replace(b"\r\n", b"\n").rstrip() + b"\n"
    payload = unit * 20000
    expected = rpc.audit(io.BytesIO(payload))
    if (expected["calls"], expected["planned_moves"], expected["totals"]["split"]) != (120000, 100000, 20000):
        raise RuntimeError("unexpected fixture")
    samples = []
    for _ in range(7):
        start = time.perf_counter()
        report = rpc.audit(io.BytesIO(payload))
        samples.append(time.perf_counter() - start)
        if report != expected:
            raise RuntimeError("inconsistent audit")
    print(json.dumps(dict(python=platform.python_version(), arch=platform.machine(),
                          pairs=stats, calls=expected["calls"], bytes=len(payload),
                          sha256=hashlib.sha256(payload).hexdigest(),
                          seconds=[round(x, 6) for x in samples],
                          median_calls_per_sec=round(expected["calls"] / statistics.median(samples))),
                     indent=2))


if __name__ == "__main__":
    if sys.argv[1:] == ["--bench"]:
        benchmark()
    else:
        unittest.main()
