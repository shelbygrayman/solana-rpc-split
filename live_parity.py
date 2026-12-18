"""Compare finalized Solana reads from REFERENCE_RPC and CANDIDATE_RPC."""

import argparse
import http.client
import json
import os
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import account_parity as parity

SIDES = ("reference", "candidate")
ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
MAX_BODY = 1024 * 1024


class Unresolved(Exception):
    """A read could not be compared. Only report fixed diagnostics."""


def base58_32(value):
    if not isinstance(value, str) or not 32 <= len(value) <= 44:
        return False
    number = 0
    for char in value:
        if char not in ALPHABET:
            return False
        number = number * 58 + ALPHABET.index(char)
    zeros = len(value) - len(value.lstrip("1"))
    return zeros + (number.bit_length() + 7) // 8 == 32


def endpoint(raw):
    try:
        url = urlsplit(raw)
        local = url.scheme == "http" and url.hostname in ("127.0.0.1", "::1")
        if (url.hostname and (url.scheme == "https" or local)
                and url.username is None and "#" not in raw and url.port != 0
                and raw.isascii() and raw.isprintable() and " " not in raw
                and "\\" not in raw):
            return url
    except ValueError:
        pass
    raise parity.Invalid("set both RPC URLs to HTTPS or numeric loopback HTTP")


def post(url, payload, timeout):
    """Direct connections only. Never follow redirects or echo network errors."""
    client = (http.client.HTTPSConnection if url.scheme == "https"
              else http.client.HTTPConnection)
    conn = client(url.hostname, url.port, timeout=timeout)
    path = (url.path or "/") + ("?" + url.query if url.query else "")
    try:
        conn.request("POST", path, body=json.dumps(payload).encode(),
                     headers={"Content-Type": "application/json", "Accept": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise Unresolved(f"HTTP {response.status}")
        raw = response.read(MAX_BODY + 1)
        if len(raw) > MAX_BODY:
            raise Unresolved("reply exceeds 1 MiB")
        if response.length:
            raise Unresolved("incomplete reply")
        return parity.decode(raw)
    finally:
        conn.close()


def fetch(url, side, method, serial, params, timeout):
    request = dict(jsonrpc="2.0", id=serial, method=method)
    if params is not None:
        request["params"] = params
    try:
        reply = post(url, request, timeout)
        if parity.index(reply, False).keys() != {serial}:
            raise parity.Invalid("wrong id")
        if "error" in reply:
            error = reply["error"]
            if ("result" in reply or not isinstance(error, dict)
                    or type(error.get("code")) is not int
                    or not isinstance(error.get("message"), str)):
                raise parity.Invalid("bad error")
            if error["code"] == -32016 and params and "minContextSlot" in params[1]:
                return None
            raise Unresolved("RPC error")
        if method == "getGenesisHash":
            if not base58_32(reply.get("result")):
                raise parity.Invalid("invalid genesis hash")
            return reply["result"]
        size = len(params[0]) if method == "getMultipleAccounts" else 1
        return parity.response(reply, method, size)
    except Unresolved as exc:
        raise Unresolved(f"{side} {method}: {exc}") from None
    except TimeoutError:
        raise Unresolved(f"{side} {method}: timeout") from None
    except (OSError, http.client.HTTPException, ValueError, OverflowError):
        raise Unresolved(f"{side} {method}: connection or invalid reply") from None


def compare(urls, keys, method="getMultipleAccounts", retries=2, timeout=5):
    parity.require(len(urls) == 2 and urls[0] != urls[1], "use two different RPC URLs")
    parity.require(method in parity.METHODS, "unsupported read")
    maximum = 100 if method == "getMultipleAccounts" else 1
    parity.require(1 <= len(keys) <= maximum and all(map(base58_32, keys)),
                   f"expected 1 to {maximum} public keys encoded as base58")
    parity.require(0 <= retries <= 5 and 0 < timeout <= 60, "invalid retry or timeout limit")
    config = {"commitment": "finalized"}
    if method != "getBalance":
        config.update(encoding="base64", dataSlice={"offset": 0, "length": 0})
    target = keys if method == "getMultipleAccounts" else keys[0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        def pair(name, serial, params=None):
            calls = [pool.submit(fetch, url, side, name, serial, params, timeout)
                     for url, side in zip(urls, SIDES)]
            return [call.result() for call in calls]

        left, right = pair("getGenesisHash", 1)
        if left != right:
            raise Unresolved("different genesis hashes, no account queries sent")
        samples = pair(method, 2, [target, config])

    def slots():
        return [sample[0] for sample in samples]

    history = [slots()]
    for attempt in range(retries):
        a, b = slots()
        if a == b:
            break
        # A minimum slot is a floor. An overshoot changes which side lags.
        lag = 0 if a < b else 1
        floor = max(a, b)
        time.sleep(0.2 * (attempt + 1))
        params = [target, dict(config, minContextSlot=floor)]
        fresh = fetch(urls[lag], SIDES[lag], method, attempt + 3, params, timeout)
        if fresh is not None:
            if fresh[0] < floor:
                raise Unresolved(f"{SIDES[lag]} returned a slot below minContextSlot")
            samples[lag] = fresh
        history.append(slots())

    if samples[0][0] != samples[1][0]:
        outcomes = ["slot_skew"] * len(keys)
    else:
        outcomes = [parity.classify(a, b) for a, b in zip(samples[0][1], samples[1][1])]
    return dict(method=method, slots=history, counts=dict(Counter(outcomes)),
                findings=[dict(key=i, code=code) for i, code in enumerate(outcomes, 1)
                          if code not in ("match", "slot_skew")])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("keys", nargs="+", help="public keys in request order")
    parser.add_argument("--method", choices=parity.METHODS, default="getMultipleAccounts")
    parser.add_argument("--retries", type=int, choices=range(6), default=2)
    parser.add_argument("--timeout", type=float, default=5, help="socket timeout in seconds")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        urls = [endpoint(os.environ.get(name, "")) for name in ("REFERENCE_RPC", "CANDIDATE_RPC")]
        report = compare(urls, args.keys, args.method, args.retries, args.timeout)
    except (parity.Invalid, Unresolved) as exc:
        rc = 2 if isinstance(exc, parity.Invalid) else 3
        if args.json:
            print(json.dumps({"error": str(exc)}))
        else:
            print(str(exc), file=sys.stderr)
        return rc
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        print(report["method"], " / finalized slots (reference, candidate)")
        for index, (a, b) in enumerate(report["slots"]):
            print(f"  {index + 1}. {a}, {b}")
        for code, count in sorted(report["counts"].items()):
            print(f"{code}: {count}")
        for item in report["findings"]:
            print("  key {key}: {code}".format(**item))
    return parity.status(report)


if __name__ == "__main__":
    sys.exit(main())
