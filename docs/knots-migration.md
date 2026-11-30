# Reuse a pruned Knots IBD

The experimental importer transfers your own Knots node's validated chainstate
into a separate, independent, pruned xbtd database. It does not download the old
block bodies again. Knots and xbtd database formats are different; sharing their
data directories is unsupported.

## Desktop steps

1. Build with `bash scripts/build.sh`, then open `bash scripts/launch-gui.sh`.
2. Connect to your local XBT node using **Existing Knots node** mode.
3. Choose **Migrate to pruned xbtd…**, select a new destination, and check source
   and disk space. The source must finish IBD and report validated chainstate.
4. Choose **Create pruned profile**. Keep the application open until completion.
   The source snapshot scan can temporarily delay Knots RPC responses.
5. Choose **Use migrated profile**, review ports in Settings, then Start.
   The new node defaults to separate ports and 2048 MiB pruning.

Original Knots files and its running process are preserved. Imported xbtd runs
without Knots afterward, validates new blocks, and advertises
`/xbtd:0.27.0-xbtd-dev.1/`. Simply monitoring Knots does not change its identity.

The source is currently pinned to **XBT Knots 29.5.1.knots20260508**. Use loopback
RPC with its existing cookie and the source's local P2P port. A different release
requires compatibility testing before enabling import. Mainnet checkpoint
961640 is mandatory. Test networks must be selected explicitly.

## What is transferred and verified

The coordinator streams Knots' official `dumptxoutset latest` snapshot through
an owner-only FIFO into a fresh xbtd database. No second full snapshot file is
required. It compares the source's canonical UTXO hash and coin count with the
converted database, independently rereading that database. It checks the full
header history, ancestry, proof of work, difficulty, activation rules,
checkpoint, and accumulated chainwork.

It also transfers a recent window of block bodies and spent-output undo data,
then rolls that window back in a temporary UTXO view and replays validation,
including scripts. Default retention permits 288 blocks of rollback. The
imported boundary is recorded; deeper reorgs are refused. Ordinary subsequent
pruning can further limit available historical data. Recovering from a reorg
beyond retained data requires rebuilding or a fresh validated import.

This **inherits your source node's historical transaction validation**. A UTXO
hash checks transfer integrity against that source; headers alone cannot prove
that all historical transactions were valid. Do not import third-party
snapshots as a substitute for your own validated node. This is not a fresh,
independent validation of the entire chain.

Wallets, keys, mempool contents, and Lightning state are not transferred. Keep
original wallet and recovery backups. Transaction/address indexes and historical
BIP157 compact-filter serving are disabled for imported profiles. This is
separate from transaction relay spam filtering; complete Knots policy parity
remains unfinished, as documented in the compatibility matrix.

## Capacity and failure handling

Preflight estimates space as 1.5 times source chainstate plus 2 GiB (with a
minimum working allowance). This is an estimate; chain growth, fragmentation,
and other applications can exhaust space. Source and destination coexist. The
importer never removes the source database. Headers and retained blocks remain
in the new profile's migration folder for inspection.

An incomplete import is marked and refused by normal node startup. Interrupted
imports do not currently resume: preserve their reports for diagnosis and retry
using a new destination. Do not force-close the GUI during an active export;
the coordinator drains a failed destination's stream so the source RPC can
finish. An OS/process crash can still interrupt the operation.

## Command line and evidence

```sh
python3 scripts/migrate-knots.py --settings /path/to/existing-settings.json \
  --destination-root /path/to/new-profile --p2p-port 8333 --preflight
python3 scripts/migrate-knots.py --settings /path/to/existing-settings.json \
  --destination-root /path/to/new-profile --p2p-port 8333
python3 scripts/check-migration.py --knots-bin /path/to/knots/bin --gui
```

The CLI creates a managed settings file; the GUI provides the simplest way to
select it. Never reuse an existing destination containing another database.

The [migration regression report](compatibility/migration-result.json) covers
genuinely pruned disposable Knots nodes, old-coin spending with Knots stopped,
reorganizations through imported undo records, restart, peer identity, reverse
P2P block propagation, and matching UTXO commitments afterward. Fixtures include
malformed script and invalid public-key point outputs retained by Core/Knots.

[Actual mainnet header verification](compatibility/mainnet-headers-result.json)
passed through height 983878. The [actual mainnet migration](compatibility/mainnet-migration-result.json)
completed with 166,777,522 UTXOs at height 983879, matching the authenticated
source commitment and replaying the retained window. The independent node then
caught up to height 983947. **Full independent mainnet IBD has not been performed.** The port remains experimental; see the
[compatibility matrix](compatibility/README.md) before replacing an existing node.
