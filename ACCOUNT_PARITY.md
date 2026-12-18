# Did that account really disappear?

A wallet shows 17 lamports on one provider and zero on another. Both calls succeeded. Before investigating the index, check whether the two nodes answered at the same slot.

[Solana's RPC migration guide](https://solana.com/upgrades/rpc-v2-0-and-agave-rpc-removal) describes how a partial Cloudbreak index can hide existing accounts. RPC Split checks the planned route. This companion compares the replies for [getBalance](https://solana.com/developers/docs/rpc/http/getbalance), [getAccountInfo](https://solana.com/developers/docs/rpc/http/getaccountinfo) and [getMultipleAccounts](https://solana.com/developers/docs/rpc/http/getmultipleaccounts).

## Try the four reads

Use Python 3.10 or newer. The checker runs offline with the standard library.

```sh
python3 account_parity.py parity.jsonl
```

```text
4 keys across 3 lines
match                   1
missing_account         1  first 3.1.2 getMultipleAccounts
slot_skew               1  first 2.1.1 getBalance
zero_balance            1  first 1.1.1 getBalance
```

The sample exits with 1. On line one, the candidate returned zero at the same finalized slot. On line two the same apparent loss came from two different slots. On line three the second account disappeared. Check the candidate's index coverage for that key and compare again against a trusted full index.

## Replay your own captures

Send the identical read to both endpoints on the same cluster. Use finalized commitment and preserve the original numbers. Capture the raw JSON before any conversion to floating point. Keep logs private and outside the repository.

```sh
python3 account_parity.py requests.jsonl reference.jsonl candidate.jsonl --json
python3 account_parity.py - --json < paired.jsonl
```

The three files must be aligned by HTTP exchange, one compact JSON object or batch per line. The first file can be the same request log used with RPC Split if it contains only the three supported methods. Alternatively put each exchange in one object with fields `request`, `reference` and `candidate`, as in [parity.jsonl](parity.jsonl). A single dash reads standard input. Each physical line has an 8 MiB limit including the newline.

* Match responses by integer or string ID within each line. IDs must be unique within a batch. The number 1 and string "1" are different IDs. Reusing IDs across lines can conceal misaligned logs.
* Retain request order within each multi-account result. Each address can be replaced with a nonempty label. Non-null account objects need only their integer `lamports` field. The tool ignores data, owner and other metadata.
* A comparison requires both replies to meet `minContextSlot`, agree on `context.slot` and use a request with finalized commitment (the default). A minimum slot is only a lower bound. Retry skewed reads or replay a common snapshot.
* Output counts key occurrences, including repeats. Each finding includes its first line, call and key position, starting at 1. Addresses, IDs, balances and RPC messages stay out of the summary.

| Exit | Meaning | Next step |
| --- | --- | --- |
| 0 | All reads matched on presence and lamports | Check how representative the sample is |
| 1 | At least one comparable difference | Inspect the first affected positions and any unresolved reads |
| 2 | Malformed, incomplete, unsupported or unreadable input | Fix the capture before drawing conclusions |
| 3 | No comparable difference, but some reads were unresolved | Retry with aligned finalized reads and healthy endpoints |

An account becoming null is `missing_account`. The reverse is `new_account`. A positive amount becoming zero is `zero_balance`. Other amount differences are `balance_changed`. Two nulls or two equal balances count as a match. An existing account with zero lamports differs from a null account.

RPC errors take precedence over slot and commitment checks. Each affected key is counted under `reference_error`, `candidate_error` or `both_error`. Other unresolved reasons are `below_min_slot`, `slot_skew` and `unfinalized`, in that order.

The checker trusts your pairing, cluster selection and the nodes' reported slots. It cannot establish which endpoint is correct, detect an omission shared by both, or verify account data. This is a targeted comparison, not full RPC schema validation.

## Reproduce the benchmark

```sh
python3 -m unittest -v test_account_parity
python3 test_account_parity.py --bench
```

A fixed matrix of 12 synthetic cases repeats at 1,000 different reference slots. Comparing only the returned values flags 7,000 differences. Checking the slot first leaves 5,000 comparable differences and 2,000 unresolved reads. The other 5,000 reads match.

| Expected outcome | Keys |
| --- | ---: |
| Account missing | 2,000 |
| Positive balance became zero | 1,000 |
| Account appeared | 1,000 |
| Other balance change | 1,000 |
| Different slots | 2,000 |
| Match | 5,000 |

One Python 3.12.16 run on an Intel Xeon Platinum 8573C processed 12,000 keys in 0.3215 seconds, about 37,330 keys per second. The benchmark times in-memory JSONL parsing, validation, matching and aggregation. It reports the median of seven runs after one warmup and checks counts on every pass. Fixture generation, disk and network time are excluded. These proportions describe the fixture only.

Separate tests cover all 576 pairs of reply orders in a four-call batch, each of 100 possible missing positions in a full multi-account response, and adapted examples from the linked Solana docs.
