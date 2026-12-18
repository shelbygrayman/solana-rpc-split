# Compare two Solana RPCs live

One provider reports a balance and another returns zero. Did they answer at the same finalized slot? Run one command against both providers, without preparing capture files.

## First comparison

Use Python 3.10 or newer and the standard library. Set `REFERENCE_RPC` and `CANDIDATE_RPC` to two trusted HTTPS endpoints on the same cluster. Use your secret manager for URLs containing API keys. For two local validators sharing the same genesis, a shell example is

```sh
export REFERENCE_RPC=http://127.0.0.1:8899
export CANDIDATE_RPC=http://127.0.0.1:9900
python3 live_parity.py 11111111111111111111111111111111
```

These ports are examples. The tool does not start validators. For a test with no providers, run `python3 test_live_parity.py --bench` instead.

The default read checks presence and lamports for 1 to 100 public keys in order. Pass additional keys separated by spaces. For a single address you can also check a specific method.

```sh
python3 live_parity.py --method getBalance --json 11111111111111111111111111111111
python3 live_parity.py --method getAccountInfo --retries 0 11111111111111111111111111111111
```

Both providers receive your IP address and the public keys you query. Use only public addresses. Provider charges or quotas may apply. No signing, transactions, redirects or automatic capture files. The CLI omits URLs, keys, balances and server messages from its report. Use [offline parity](ACCOUNT_PARITY.md) for private logs.

## How to read the result

Each slot pair lists the reference first. For example, `[[100, 99], [100, 101], [101, 101]]` means the candidate caught up and passed the reference. The checker then refreshed the reference and compared only the two replies at 101.

1. Ask both endpoints for [getGenesisHash](https://solana.com/developers/docs/rpc/http/getgenesishash) concurrently. If either check fails or the genesis hashes differ, stop before sending addresses.
2. Send the same finalized read concurrently. [getMultipleAccounts](https://solana.com/developers/docs/rpc/http/getmultipleaccounts) and [getAccountInfo](https://solana.com/developers/docs/rpc/http/getaccountinfo) request a zero length data slice. [getBalance](https://solana.com/developers/docs/rpc/http/getbalance) returns a number and cannot distinguish a missing account from zero.
3. Retry only the lagging endpoint with the higher slot as `minContextSlot`. That sets a floor. The node can return a newer slot. When the node reports that the minimum is unavailable, keep the prior pair and spend one retry. A successful response below the floor stops the comparison.
4. Compare presence and lamports only at equal slots. A finding identifies the key by position starting at 1. Use the original input order to investigate.

| Exit | Interpretation |
| --- | --- |
| 0 | All requested values matched |
| 1 | At least one difference at a shared finalized slot |
| 2 | Invalid arguments, keys or endpoint configuration |
| 3 | Unresolved slot skew, cluster mismatch, transport failure or invalid provider reply |

With `--json`, completed reads return `method`, `slots`, `counts` and `findings`. A failed provider check returns an `error` string. Always check the exit code. A match cannot rule out a shared omission. A difference cannot identify the correct provider. The tool trusts reported slots, genesis hashes and account ordering. It ignores account data and ownership.

Each run makes four initial POSTs at most, plus up to two retries by default. Set `--retries` from 0 to 5. Retry delays grow by 200 ms each time. The default `--timeout 5` is a socket timeout in seconds, not a deadline for the entire run. Replies are capped at 1 MiB each. HTTP is accepted only on 127.0.0.1 and ::1. Connections are direct and do not use proxy environment variables.

## Reproduce the benchmark

```sh
python3 -m unittest -v test_live_parity
python3 test_live_parity.py --bench
```

Two local HTTP servers replay six scripted scenarios 20 times each with 100 keys per comparison. The scenarios cover immediate matches and omissions, delayed matches and omissions, an overshoot and a node that cannot meet the minimum. Each comparison checks its expected result. The first column below uses just the initial replies from the same runs.

| Outcome | Initial pair | Up to two retries |
| --- | ---: | ---: |
| Matched | 2,000 | 6,000 |
| Missing on candidate | 2,000 | 4,000 |
| Different slots | 8,000 | 2,000 |
| Total account reads compared or deferred | 12,000 | 12,000 |
| HTTP requests including cluster checks | 480 | 600 |

The extra 120 requests aligned 6,000 more key positions in this fixture. Retry sleeps are disabled for the benchmark. It tests comparison logic and request counts on loopback. It does not measure public RPC latency, reliability or typical mismatch rates.
