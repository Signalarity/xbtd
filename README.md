# xbtd

An experimental Go full-node port of btcd for **Bitcoin BLAKE2b (XBT/BTCB2)**.
Based on btcd v0.27.0. The pinned XBT reference is Bitcoin Knots
**v29.5.1.knots20260508**, commit
`b4c8f9f4aa5715c98d0d550fc1395c2cc7a416f1`.

The node builds and interoperates with official Knots on an isolated regtest,
including SHA256d → BLAKE2b activation, unified ECDSA and Schnorr payments,
and persistence of extended block headers. This is a development port:
**full mainnet synchronization and complete Knots relay-filter parity have not
been demonstrated**. See the [compatibility matrix](docs/compatibility/README.md)
for implemented rules, test evidence, and remaining work.

## Build

Install Go **1.27.4** or later, Git, and Bash. From this directory:

```sh
bash scripts/build.sh
bin/xbtd --version
```

Outputs: `bin/xbtd`, `bin/xbtctl`, and `bin/xbtd-migrate`. The repository includes a `go.work` and
local module replacements: retain the complete checkout. These ensure the node
uses this fork's wire, script, and network implementations instead of silently
linking upstream Bitcoin implementations. It does not contain a wallet.

On the development machine, Go is also available at
`../build/xbtd-tools/go/bin/go`; prepend that directory to PATH when needed.

## Desktop GUI

Double-click **xbtd Desktop**, or run `bash scripts/launch-gui.sh`.
The native black/gray GUI includes node start/stop controls, live status,
configurable options, a peer table, a live connection map, and logs.
It can monitor an existing local XBT Knots node via read-only RPC, or migrate its
validated state into an independent pruned xbtd profile without another IBD.
See the [migration guide](docs/knots-migration.md) for requirements and trust limits. The development desktop is configured to reconnect to its existing Knots
node automatically. Fresh installations default to managed local regtest;
managed nodes never start automatically. Mainnet and testnet4 can be selected
in Settings, with isolated data profiles. The connection map
shows actual peers, without external IP geolocation or invented remote links.

Requires Python 3 and PyQt5 (`sudo apt install python3-pyqt5` on Debian/Raspberry
Pi OS; already installed on the development machine). Install its desktop/menu
shortcut with `python3 scripts/install-desktop.py`. The previous **xbtd — Test
Node** terminal shortcut remains available. See the [GUI guide](gui/README.md)
for options, ports, data locations, and verification instructions.

Independent nodes advertise `/xbtd:0.27.0-xbtd-dev.1/` to peers and through
`getnetworkinfo`. Monitoring an existing Knots node preserves its Knots identity.

## DATUM mining

See the [DATUM integration guide](docs/datum-mining.md) for verified TLS RPC,
Stratum compatibility, the separate gateway build, and guarded migration handover.

## Isolated regression network

```sh
bin/xbtd --regtest --blake2bheight=20 --rdtsexpiry=1819756800 \
  --blake2bheadline='xbtd isolated compatibility test' \
  --listen=127.0.0.1:18445 --rejectnonstd
```

Regtest coins have no market value. The fork is unscheduled on regtest unless
explicitly enabled. Mainnet's activation, maturity, expiry, and checkpoint cannot
be overridden using these test options.

Default data/config directory is `~/.xbtd` on Linux, separate from Knots and
btcd. The sample configuration is embedded; first launch generates random RPC
credentials in a file restricted to the owner. Mainnet RPC uses **8336** and
regtest RPC uses **18336**. TLS is enabled by default. Keep the RPC listener on
localhost. Use `bin/xbtctl --regtest getblockchaininfo` with those credentials.
Mainnet P2P retains port 8333; use `--listen=127.0.0.1:8335` to run alongside
another XBT node. Never point xbtd at an existing Knots or btcd database.

## Verify

```sh
bash scripts/test.sh
python3 scripts/check-knots-regtest.py --knots-bin /path/to/official/knots/bin
```

The first command runs the root and all nine nested Go module test suites.
The second requires official XBT Knots 29.5.1 binaries and uses fresh temporary
node directories, local ports, and disposable wallets. It does not access a
user's existing node or transact on mainnet. It records successful checks in
[regtest-result.json](docs/compatibility/regtest-result.json).

Independent Knots fixtures verify all 166 unified signature hashes and the
extended-header hashing profiles. Additional tests cover the 25,919/25,920-block
maturity boundary, historical maturity schedule, expiry ancestry, old-output
script grandfathering, output limits, and verified-key data-carrier accounting.
GitHub Actions builds and tests the complete workspace.

## Scope and remaining work

Implemented: extended BLAKE2b headers and hashes, activation target adjustment,
mandatory activation headline, XBT service-bit negotiation, mainnet fork
checkpoint, unified signature validation, reduced-data consensus checks, and
mainnet's 25,920-block coinbase maturity. Testnet4 schedules are configured but
have not been verified against its full live chain.

Relay policy includes reduced-data standard flags, post-verification exact-key
credit, bare pubkey/multisig restrictions, Runes/CAT21 checks, and aggregate
OP_RETURN plus unproven-key accounting. **This is not the full Knots policy
engine.** Package script-reuse checks, complete dead-branch accounting,
Counterparty/OLGA/OPNet/BPUB detection, configurable policy bounds, and data-carrier
fee weighting still need implementation and differential tests. The migration test confirms reverse P2P block propagation to a pruned Knots peer;
broader network interoperability still requires testing.
Upstream btcd package and RPC limitations remain. Do not describe this version as fully
Knots-compliant or use its policy results as evidence that Knots will relay a
transaction.

The six-month delay concerns **mined coinbase outputs**, not ordinary payments.
It is 25,920 blocks, approximately 180 days at the target block interval.

## Attribution

btcd and this port use the [ISC license](LICENSE). Upstream documentation is
preserved in [UPSTREAM_README.md](docs/UPSTREAM_README.md). Knots-derived filter
algorithms retain attribution and the [MIT notice](docs/compatibility/KNOTS-LICENSE).
Reference commits and fixture hashes are recorded in
[reference.json](docs/compatibility/reference.json). Downloaded reference source
was pinned and hashed; its release signature was not independently verified.
