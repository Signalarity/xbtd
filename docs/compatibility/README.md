# Compatibility status

Reference: [XBT Knots v29.5.1.knots20260508](https://github.com/bitcoinknots/bitcoin/releases/tag/v29.5.1.knots20260508).
This is a development snapshot, not a consensus audit or a completed port of all
Knots policy options. "Implemented" refers to code and named tests; it does not
establish agreement over every historical mainnet block.

| Area | Status and evidence |
| --- | --- |
| BLAKE2b header-v2, four hashing profiles | Independent Knots fixture, wire round-trip; P2P activation and persisted restart tested |
| SHA256d shared history | Upstream blockchain tests; isolated transition at height 20 |
| Mainnet activation | Height 961640, target shift 22, mandatory headline; fork checkpoint pinned |
| Unified legacy/SegWit/Taproot hashes | All 166 independent Knots vectors pass |
| Unified real signatures | Disposable Knots wallet payment confirmed across nodes; see recorded regtest results for exact coverage |
| Six-month coinbase maturity | 25,920 blocks for covered coinbases from 979919; rejects depth 25,919, accepts depth 25,920 |
| Historical maturity | Window [973440,979920); 6480-block requirement for covered coins, matching pinned source |
| RDTS expiry | Parent MTP < 1819756800; covered coinbases retain long maturity after expiry; new coins whose own parent MTP is past expiry use ordinary maturity |
| RDTS consensus | 800000 weight; 34-byte ordinary / 83-byte OP_RETURN output scripts; 256-byte pushes; reduced Taproot control depth; annex ban; executed Tapscript IF/NOTIF ban |
| Knots #520 flags | Old inputs grandfather mandatory reduced-data flags only; annex ban remains. Per-input element-size test included |
| Relay standard flags | Reduced-data restrictions remain policy even before activation and after consensus expiry on scheduled networks |
| Knots #470 key credit | Exact serialized keys recorded after successful ECDSA/Schnorr verification, including cache hits; per-input records; static and observed-key recount; matches reference adversarial key-accounting cases |
| Bare pubkeys/multisig, Runes, CAT21, bare data | Default policy checks implemented; broader policy equivalence unverified |
| Knots #514 package script reuse | **Not implemented**. btcd's batched testmempoolaccept is not Knots package validation; submitpackage admission unsupported |
| Knots #298 configurable policy bounds | **Not implemented**. Do not pass Knots-only policy flags expecting the same behavior |
| Complete dead-branch / dropped-data accounting | **Not implemented** beyond RDTS script restrictions |
| Counterparty, OLGA, OPNet, BPUB | **Not implemented** |
| Data-carrier surcharge and strict sigop fees | **Not implemented** |
| Latest networking DoS patch | btcd has independent bounded inventory/handshake code; no claim of a line-for-line Core patch port or completed equivalent audit |
| Reverse block propagation | Migration regression test confirms a pruned Knots peer receives and accepts the independently advanced xbtd block over P2P |
| Pruned-state migration | Official snapshot v2 conversion, stored UTXO commitment, full header verification, retained undo replay, old-coin spend, reorgs, restart and Qt workflow pass on genuinely pruned regtest; actual mainnet transfer of 166,777,522 UTXOs completed and xbtd caught up; historical validation inherited |
| Actual mainnet headers | All headers through 983878 pass independent PoW, difficulty, activation, checkpoint and chainwork checks; this does not validate historical transaction bodies |
| DATUM templates and Stratum | Real gateway accepts legacy RPC replies, complete witness output scripts and TLS certificate verification. Subscription, authorization, jobs, and pool-accepted mainnet hardware shares were observed. |
| Shrike wallet RPC | Shrike 2.5.6-blake2b.2 connected over local HTTPS and broadcast a mainnet consolidation through xbtd. xbtd and Knots verified confirmation. On the pruned setup, the optional local Knots history bridge serves the existing watch wallet's history to Shrike. |
| Peer identity | Real P2P handshake and Knots getpeerinfo report /xbtd:0.27.0-xbtd-dev.1/ |
| Full mainnet IBD, adversarial cross-node reorgs, maturity differential chain | **Not yet verified** |
| Testnet4 live history | Parameters configured, full-chain compatibility unverified; upstream BTC-only DNS seeds removed |
| Legacy BTC testnet3/signet/simnet | Retained upstream testing networks; they are not XBT mainnet |

## Validation commands

`bash scripts/test.sh` exercises the root module and nine nested modules.
`python3 scripts/check-knots-regtest.py --knots-bin ...` starts two local,
disconnected-from-mainnet nodes. Output is stored only after all checks pass.
The report does not establish mainnet readiness.

`reference.json` pins source commits and fixture hashes. `knots-release.json`
contains the retrieved GitHub release metadata. The pinned source must be
rechecked when the reference release changes. Policy updates and hard-fork
updates require separate test coverage; a passing block-validation test cannot
prove that relay filters match.

## Next release gates

1. Finish policy accounting and package checks above, with comparison against
   actual Knots accept/reject results including the published bypass examples.
2. Differential-test maturity activation, ancestry across RDTS expiry, invalid
   blocks, and reorgs on both implementations.
3. Validate actual mainnet boundary blocks and perform full independent IBD.
4. Audit network resource bounds, RPC interoperability, and mining integration.

No existing node was replaced, no private user wallet was read, and no mainnet
funds were used by the compatibility test.
