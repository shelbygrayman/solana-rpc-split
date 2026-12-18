# Solana RPC Split

A wallet asks for a balance and a recent blockhash in one HTTP batch. Under the proposed Agave v5 routing plan, Cloudbreak handles the balance and Superbank handles the blockhash. Sending the signed transaction still needs Agave.

**Which calls in your own capture need a different backend?** Replay a redacted request log locally. See which batches need splitting, the smallest set of services that covers the requests, and the first line to investigate for each finding.

[![Verify RPC split](https://github.com/shelbygrayman/solana-rpc-split/actions/workflows/test.yml/badge.svg)](https://github.com/shelbygrayman/solana-rpc-split/actions/workflows/test.yml)

**Did a balance drop to zero after a provider switch?** [Compare two live RPCs](./LIVE_PARITY.md) or [replay saved replies offline](./ACCOUNT_PARITY.md). Both tools check that the providers answered at the same finalized slot before flagging a difference.

## Try the six call wallet example

Download [Split.html](./Split.html) with GitHub's download button and open it locally. Switch off Cloudbreak to see which calls lose coverage. The file includes the sample and runs offline.

For the CLI, use Python 3.10 or newer. No dependencies, keys or RPC endpoint needed.

```sh
git clone https://github.com/shelbygrayman/solana-rpc-split.git
cd solana-rpc-split
python3 rpc_split.py wallet.jsonl
python3 rpc_split.py wallet.jsonl --services agave --json
```

The second replay intentionally exits with code 1. Agave alone would cover just one of the six calls in this scenario.

| Sample request | Primary service in the plan | What to check |
| --- | --- | --- |
| getBalance | Cloudbreak | A partial index can make an account appear empty |
| getLatestBlockhash | Superbank | The sample requests processed commitment |
| sendTransaction | Agave | Keep live submission available |
| getSignatureStatuses | Superbank | Recent status queries depend on cache coverage |
| getHealth | Cloudbreak or Superbank | Compare slots separately to check lag |
| getProgramAccounts | Cloudbreak | Verify program indexing and filters |

The example contains placeholder transaction and signature data. Nothing is sent. A route match says nothing about whether a transaction is valid.

## Test your own workload

Use UTF-8 JSON Lines with one Solana JSON-RPC 2.0 request or nonempty batch per line. Keep batch boundaries intact. Include positional params if you need commitment and signature history checks. No response bodies, WebSocket subscriptions or provider log wrappers. Redact secrets before capture. Keep captures outside the repository.

```json
[{"jsonrpc":"2.0","method":"getSlot","id":1},{"jsonrpc":"2.0","method":"getLatestBlockhash","id":2}]
```

This batch can stay together on Superbank. A fixed rule sending getSlot to Cloudbreak would split it unnecessarily.

```sh
python3 rpc_split.py - --json --fail-on unknown,missing,split,processed < capture.jsonl
```

* Exit 0 means none of the selected findings fired. Exit 1 means a selected finding fired. Exit 2 indicates invalid input, arguments or a read error.
* The default gates are `unknown,missing`. Override with a comma separated list, `all` or `none`. Additional codes are `split`, `processed`, `status`, `lag`, `index`, `program` and `module`. A warning identifies something to verify, not a proven outage.
* The CLI streams up to 8 MiB per line and rejects duplicate keys. It reports known method names, counts and the first location as line.item, both starting at 1. Unknown names are grouped under `?`. Request IDs and parameter values are omitted.
* An unrecognized or missing route makes the overall cover unresolved. A split is counted only when every member has a route and no single enabled backend covers the whole batch. Shared methods can use either listed service. The checker assumes required optional modules are installed and flags their use.
* The HTML preview uses the browser JSON parser, which keeps the last duplicate key. Use the CLI for CI. Neither tool validates method arguments or inspects provider configuration.

## Reproduce the benchmark

```sh
python3 -m unittest -v
python3 test_split.py --bench
```

To verify the optional offline preview, run `node test_preview.cjs` with Node 20 or later. It checks 23,328 cases across all ordered pairs and all eight service combinations, plus the sample controls. It uses a minimal DOM and does not check browser rendering.

The test fixture freezes the Foundation's routing table separately from the implementation. Every ordered pair of its 54 methods is checked, including repeats. The fixed baseline assigns each method to its first listed service, so shared calls always go to Cloudbreak. The checker tests whether the batch has any common service. These are routing decisions under one published model, not production traffic frequencies.

| 2,916 pairs | Required splits detected | Unnecessary splits |
| --- | ---: | ---: |
| Fixed primary service | 1,846 / 1,846 | 60 |
| RPC Split | 1,846 / 1,846 | 0 |

On one x86_64 Intel Xeon Platinum 8573C runner with CPython 3.12.16, replaying 120,000 synthetic calls took a median **0.815 seconds** (147,294 calls/s). One warmup and seven timed in-memory passes over 20,000 copies of the sample. Parsing, validation and aggregation are included. Disk, networking and output are excluded. Each pass checks its result against the warmup. The script prints raw timings and a payload SHA-256 for comparison.

The seven passes took 0.831637, 0.832804, 0.806161, 0.782394, 0.814695, 0.787608 and 0.857784 seconds.

## Scope and sources

Snapshot dated 17 December 2026. The [Solana Foundation migration plan](https://solana.com/upgrades/rpc-v2-0-and-agave-rpc-removal) lists 31 planned moves and 23 retained HTTP methods. The six scan methods covered by [Agave PR 17068](https://github.com/anza-xyz/agave/pull/17068) are counted separately within the 31. The full change is still a proposal. Hosted providers may handle routing behind one URL.

The map follows primary routes in the Foundation table. It keeps live simulation and getAgGenesisCert on Agave, excludes optional fallback implementations and treats vendor extensions as unknown. Compare against [Solana RPC specs](https://github.com/solana-rpc/specs) and your provider before changing production routing.
