"""Audit Solana HTTP JSON-RPC captures against the planned Agave v5 split."""
import argparse
import json
import sys
from collections import Counter
from itertools import combinations

PLAN = "2026-12-17"
A, C, S = "agave", "cloudbreak", "superbank"
SERVICES = (A, C, S)
# Solana Foundation, "Where Each Method Goes". Prefer live-bank simulation.
GROUPS = {
    (A,): """
        sendTransaction simulateTransaction requestAirdrop getFeeForMessage
        getRecentPrioritizationFees getClusterNodes getLeaderSchedule getSlotLeader
        getSlotLeaders getIdentity getEpochInfo getInflationGovernor getInflationRate
        getBlockCommitment getBlockProduction getRecentPerformanceSamples
        getHighestSnapshotSlot getMaxRetransmitSlot getMaxShredInsertSlot
        getMinimumBalanceForRentExemption getStakeMinimumDelegation getAgGenesisCert
        getVatActiveSetRankMap""",
    (C,): """
        getAccountInfo getMultipleAccounts getBalance getProgramAccounts
        getTokenAccountsByOwner getTokenAccountsByDelegate getTokenAccountBalance
        getTokenSupply getGenesisHash getVersion getSupply getLargestAccounts
        getTokenLargestAccounts getVoteAccounts""",
    (S,): """
        getTransaction getSignaturesForAddress getSignatureStatuses getBlock
        getBlocks getBlocksWithLimit getBlockHeight getBlockTime getTransactionCount
        getLatestBlockhash isBlockhashValid getFirstAvailableBlock minimumLedgerSlot
        getInflationReward getEpochSchedule""",
    (C, S): "getSlot getHealth",
}
ROUTES = {m: group for group, methods in GROUPS.items() for m in methods.split()}
SCANS = set("""getProgramAccounts getTokenAccountsByOwner getTokenAccountsByDelegate
               getSupply getLargestAccounts getTokenLargestAccounts""".split())
MODULES = {
    "getSupply": "supply",
    "getLargestAccounts": "largest-accounts",
    "getTokenLargestAccounts": "token-largest-accounts",
    "getVoteAccounts": "vote-accounts",
}
PROGRAM_SCANS = SCANS - MODULES.keys()
ADVICE = {
    "missing": "Add a listed backend or check your provider's routing.",
    "unknown": "Review this method locally. No route assumed.",
    "split": "Dispatch batch members separately and correlate responses by ID.",
    "processed": "Check support for processed or request confirmed if appropriate.",
    "status": "Verify recent signature coverage. Missing caches can yield nulls.",
    "lag": "Compare slots to a reference node. Health alone cannot measure lag.",
    "index": "Check full index coverage. Excluded accounts can look empty.",
    "program": "Check program coverage and token query filters.",
    "module": "Check the indicated optional Cloudbreak module and prerequisites.",
}
LIMIT = 8 * 1024 * 1024


class CaptureError(ValueError):
    pass


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CaptureError("duplicate JSON key")
        result[key] = value
    return result


def invalid_number(_):
    raise CaptureError("invalid number")


def records(stream):
    line = 0
    while raw := stream.readline(LIMIT + 1):
        line += 1
        if len(raw) > LIMIT:
            raise CaptureError(f"line {line}: exceeds 8 MiB")
        if not raw.strip():
            continue
        try:
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs,
                               parse_constant=invalid_number)
        except (ValueError, RecursionError):
            raise CaptureError(f"line {line}: invalid or ambiguous JSON") from None
        if value == []:
            raise CaptureError(f"line {line}: empty batch")
        yield line, value


def minimum_plans(groups, available):
    """Find every smallest service set covering all observed route groups."""
    for size in range(1, len(available) + 1):
        plans = [list(p) for p in combinations(available, size)
                 if all(set(p).intersection(g) for g in groups)]
        if plans:
            return plans
    return []


def cautions(method, params):
    config = params[-1] if params and isinstance(params[-1], dict) else {}
    if config.get("commitment") == "processed":
        yield "processed"
    if method == "getSignatureStatuses" and config.get("searchTransactionHistory") is not True:
        yield "status"
    if method == "getHealth":
        yield "lag"
    if method in ("getBalance", "getMultipleAccounts", "getAccountInfo"):
        yield "index"
    if method in PROGRAM_SCANS:
        yield "program"
    if method in MODULES:
        yield "module"


def audit(stream, services=SERVICES):
    available = tuple(s for s in SERVICES if s in services)
    counts, issues, first = Counter(), Counter(), {}
    calls = batches = moved = scans = 0

    def note(code, method, line, item):
        key = (code, method)
        issues[key] += 1
        first.setdefault(key, (line, item))

    for line, data in records(stream):
        batch = isinstance(data, list)
        batches += int(batch)
        common = set(available)
        complete = True
        for item, req in enumerate(data if batch else [data], 1):
            if not (isinstance(req, dict) and req.get("jsonrpc") == "2.0"
                    and isinstance(req.get("method"), str) and req["method"].strip()
                    and isinstance(req.get("params", []), list)
                    and "result" not in req and "error" not in req):
                raise CaptureError(f"line {line}, item {item}: expected Solana request")
            calls += 1
            method = req["method"]
            routes = ROUTES.get(method)
            if routes is None:
                note("unknown", "?", line, item)
                complete = False
                continue
            counts[method] += 1
            if not set(routes).intersection(available):
                note("missing", method, line, item)
                complete = False
            common.intersection_update(routes)
            if A not in routes:
                moved += 1
                scans += int(method in SCANS)
                for code in cautions(method, req.get("params", [])):
                    note(code, method, line, item)
        if batch and complete and not common:
            note("split", "batch", line, None)

    if not calls:
        raise CaptureError("empty capture")
    totals = Counter()
    findings = []
    for (code, method), count in sorted(issues.items()):
        totals[code] += count
        line, item = first[code, method]
        findings.append(dict(code=code, method=method, count=count, line=line, item=item))
    methods = {m: dict(calls=n, routes=list(ROUTES[m]), module=MODULES.get(m))
               for m, n in sorted(counts.items())}
    plans = [] if totals["unknown"] else minimum_plans({ROUTES[m] for m in counts}, available)
    return dict(plan=PLAN, services=list(available), calls=calls, batches=batches,
                planned_moves=moved, scan_calls=scans, minimum_service_sets=plans,
                methods=methods, totals=dict(totals), findings=findings,
                advice={code: ADVICE[code] for code in totals})


def render(report):
    print(f"Solana RPC split   /   Agave v5 plan   /   {PLAN}")
    print(f"{report['calls']:,} calls   {report['batches']:,} batches   "
          f"{report['planned_moves']:,} planned moves   scan calls {report['scan_calls']:,}")
    plans = [" + ".join(p) for p in report["minimum_service_sets"]]
    print("Smallest cover:", " or ".join(plans) or "unresolved")
    for method, row in report["methods"].items():
        module = f" [{row['module']}]" if row["module"] else ""
        print(f"{row['calls']:>8,}  {method:<34} {' or '.join(row['routes'])}{module}")
    for f in report["findings"]:
        location = str(f["line"]) + (f".{f['item']}" if f["item"] else "")
        print(f"{f['code']:12} {f['method']} x{f['count']}  first {location}")
    for code, advice in report["advice"].items():
        print(f"{code:12} {advice}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", nargs="?", default="-", help="JSONL file or - for stdin")
    parser.add_argument("--services", default=",".join(SERVICES), help="comma-separated backends")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--fail-on", default="unknown,missing",
                        help="comma-separated codes, all, or none: " + ", ".join(ADVICE))
    args = parser.parse_args(argv)
    services = set(args.services.split(","))
    gates = {"all": set(ADVICE), "none": set()}.get(args.fail_on, set(args.fail_on.split(",")))
    if services.difference(SERVICES) or gates.difference(ADVICE):
        parser.error("unknown service or finding code")
    try:
        if args.capture == "-":
            report = audit(sys.stdin.buffer, services)
        else:
            with open(args.capture, "rb") as stream:
                report = audit(stream, services)
    except CaptureError as exc:
        print(exc, file=sys.stderr)
        return 2
    except OSError:
        print("cannot read capture", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, sort_keys=True, indent=2))
    else:
        render(report)
    return int(bool(gates.intersection(report["totals"])))


if __name__ == "__main__":
    sys.exit(main())
