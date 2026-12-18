"""Compare Solana account presence and lamports across two offline captures."""

import argparse
import json
import sys
from collections import Counter
from itertools import zip_longest
from contextlib import ExitStack

LIMIT = 8 * 1024 * 1024
METHODS = ("getBalance", "getAccountInfo", "getMultipleAccounts")
SOURCES = ("request", "reference", "candidate")
DIFFERENCES = {"zero_balance", "missing_account", "new_account", "balance_changed"}
UNRESOLVED = {"slot_skew", "unfinalized", "below_min_slot", "reference_error",
              "candidate_error", "both_error"}


class Invalid(ValueError):
    """Only include static messages and positions, never raw input."""


def require(condition, message):
    if not condition:
        raise Invalid(message)


def unsigned(value):
    require(type(value) is int and 0 <= value < 2**64, "expected a u64")
    return value


def unique(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, "duplicate JSON key")
        obj[key] = value
    return obj


def reject_constant(_):
    raise Invalid("invalid JSON number")


def decode(raw):
    require(len(raw) <= LIMIT, "line exceeds 8 MiB")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                          parse_constant=reject_constant)
    except Invalid:
        raise
    except (ValueError, RecursionError):
        raise Invalid("invalid UTF-8 or JSON") from None


def index(payload, batch):
    require(isinstance(payload, list) == batch, "batch shape differs")
    items = payload if batch else [payload]
    require(items, "empty batch")
    result = {}
    for item in items:
        require(isinstance(item, dict) and item.get("jsonrpc") == "2.0",
                "expected JSON-RPC 2.0 object")
        key = item.get("id")
        require(type(key) in (int, str), "expected integer or string id")
        require(key not in result, "duplicate id within batch")
        result[key] = item
    return result


def query(item):
    method = item.get("method")
    require(method in METHODS, "unsupported method")
    args = item.get("params")
    require(isinstance(args, list) and len(args) in (1, 2), "invalid params")
    keys = args[0] if method == "getMultipleAccounts" else [args[0]]
    require(isinstance(keys, list) and 1 <= len(keys) <= 100
            and all(isinstance(k, str) and k.strip() for k in keys),
            "expected 1 to 100 nonempty account labels")
    config = args[1] if len(args) == 2 else {}
    require(isinstance(config, dict), "expected config object")
    level = config.get("commitment", "finalized")
    require(level in ("processed", "confirmed", "finalized"), "bad commitment")
    return method, len(keys), level, unsigned(config.get("minContextSlot", 0))


def response(item, method, size):
    require(("result" in item) != ("error" in item), "expected result or error")
    if "error" in item:
        error = item["error"]
        require(isinstance(error, dict) and type(error.get("code")) is int
                and isinstance(error.get("message"), str), "bad RPC error")
        return None
    result = item["result"]
    require(isinstance(result, dict) and "value" in result
            and isinstance(result.get("context"), dict), "missing value or context")
    slot = unsigned(result["context"].get("slot"))
    value = result["value"]
    if method == "getBalance":
        return slot, [unsigned(value)]
    accounts = value if method == "getMultipleAccounts" else [value]
    require(isinstance(accounts, list) and len(accounts) == size,
            "account count differs from request")
    balances = []
    for account in accounts:
        require(account is None or isinstance(account, dict), "invalid account")
        balances.append(None if account is None else unsigned(account.get("lamports")))
    return slot, balances


def classify(old, new):
    if old == new:
        return "match"
    if new is None:
        return "missing_account"
    if old is None:
        return "new_account"
    if new == 0:
        return "zero_balance"
    return "balance_changed"


def compare(request, reference, candidate):
    """Yield one outcome per key, in request order. Positions start at one."""
    batch = isinstance(request, list)
    calls, before, after = (index(data, batch) for data in (request, reference, candidate))
    require(calls.keys() == before.keys() == after.keys(), "reply ids differ from request")
    for pos, (key, call) in enumerate(calls.items(), 1):
        method, size, level, minimum = query(call)
        left = response(before[key], method, size)
        right = response(after[key], method, size)
        reason = None
        if left is None and right is None:
            reason = "both_error"
        elif left is None:
            reason = "reference_error"
        elif right is None:
            reason = "candidate_error"
        elif min(left[0], right[0]) < minimum:
            reason = "below_min_slot"
        elif left[0] != right[0]:
            reason = "slot_skew"
        elif level != "finalized":
            reason = "unfinalized"
        for i in range(size):
            code = reason or classify(left[1][i], right[1][i])
            yield code, method, pos, i + 1


def lines(stream):
    while raw := stream.readline(LIMIT + 1):
        yield raw


def replay(streams):
    """Use a combined JSONL file or three aligned JSONL streams."""
    counts = Counter()
    first = {}
    row = 0
    for row, parts in enumerate(zip_longest(*(lines(s) for s in streams)), 1):
        try:
            require(None not in parts, "file lengths differ")
            if len(parts) == 1:
                obj = decode(parts[0])
                require(isinstance(obj, dict) and all(s in obj for s in SOURCES),
                        "expected request, reference and candidate")
                triple = [obj[s] for s in SOURCES]
            else:
                triple = [decode(p) for p in parts]
            for code, method, pos, key in compare(*triple):
                counts[code] += 1
                if code != "match" and code not in first:
                    first[code] = dict(line=row, call=pos, key=key, method=method)
        except Invalid as exc:
            raise Invalid(f"line {row}: {exc}") from None
    require(row, "empty capture")
    return dict(lines=row, keys=sum(counts.values()), counts=dict(counts), first=first)


def status(report):
    codes = set(report["counts"])
    if codes & DIFFERENCES:
        return 1
    if codes & UNRESOLVED:
        return 3
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", help="combined JSONL or request reference candidate")
    parser.add_argument("--json", action="store_true", help="emit a machine-readable summary")
    args = parser.parse_args(argv)
    if len(args.files) not in (1, 3) or args.files.count("-") > 1:
        parser.error("supply one or three files, with at most one stdin (-)")
    try:
        with ExitStack() as stack:
            streams = [sys.stdin.buffer if p == "-" else stack.enter_context(open(p, "rb"))
                       for p in args.files]
            report = replay(streams)
    except (Invalid, OSError) as exc:
        print(str(exc) if isinstance(exc, Invalid) else "cannot read capture", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        print(f"{report['keys']} keys across {report['lines']} lines")
        for code, count in sorted(report["counts"].items()):
            loc = report["first"].get(code)
            suffix = ("  first {line}.{call}.{key} {method}".format(**loc) if loc else "")
            print(f"{code:18} {count:>6}{suffix}")
    return status(report)


if __name__ == "__main__":
    sys.exit(main())
