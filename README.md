# xbtd

An experimental Go full-node port of btcd for **Bitcoin BLAKE2b (XBT/BTCB2)**.
Based on btcd v0.27.0. The pinned XBT reference is Bitcoin Knots
**v29.5.1.knots20260508**, commit
`b4c8f9f4aa5715c98d0d550fc1395c2cc7a416f1`.

The node builds and interoperates with official Knots on an isolated regtest,
including SHA256d → BLAKE2b activation, unified ECDSA and Schnorr payments,
and persistence of extended block headers. An operator reports completing a
fresh XBT mainnet sync in full archival mode on a Raspberry Pi 5 over several
days. That node is now in service. Complete Knots relay-filter parity remains
unverified. See the [compatibility matrix](docs/compatibility/README.md) for
implemented rules, test evidence, and remaining work.

Thanks to the btcsuite developers, Luke Dashjr and the Bitcoin Knots contributors,
the upstream DATUM team, and Maveth and iohzrd for the XBT DATUM build.
See the [project credits](CREDITS.md).

## Install xbtd Desktop

Download [xbtd Desktop 0.27.2](https://github.com/Signalarity/xbtd/releases/tag/v0.27.2)
for Ubuntu 24.04 on AMD64 or ARM64. Verify the matching `.deb` against its
SHA-256 checksum and install it with
`sudo apt install ./xbtd-desktop_0.27.2_<architecture>.deb`. The package
includes the XBT-compatible DATUM gateway and installs its runtime libraries.
Launch **xbtd Desktop** from the application menu.

Node operators and miners running an older build should upgrade promptly.
Version 0.27.2 fixes a consensus validation discrepancy affecting certain
native Pay-to-Anchor spends. Earlier Desktop releases have been withdrawn.

For a browser view of a running managed profile, run `xbtd-web-dashboard`
and open `http://127.0.0.1:8787/` on the node host. The dashboard shows sync,
peer proof and transport, traffic, DATUM shares and block templates, and read-only
balances and recent transactions for loaded wallets. For a checkout, run
`python3 gui/web_dashboard.py --settings-file /path/to/settings.json` from
the xbtd repository. Use `--datum-config /path/to/datum-xbtd.json` if the
gateway configuration is stored separately. The dashboard serves loopback
traffic and uses the profile's authenticated local RPC.

On first launch, choose **Pruned** or **Full archival** for XBT mainnet.
Pruned starts with a 2048 MiB target and allows a minimum of 1536 MiB.
The target covers retained block files. The index and chainstate use additional
disk space. An archival database requires space for the entire chain.
Choose **Advanced settings** for regtest, testnet4, or an existing Knots node.
Existing XBT Knots users can also attach read-only
or [migrate a verified pruned profile](docs/knots-migration.md). Each managed
profile uses its own storage. A pruned database needs a fresh sync to regain
full history.

Mainnet P2P defaults to **8333** for new Desktop profiles. To accept public
IPv4 peers, enable listening and **Allow connections from outside this
computer**, forward the TCP peer port to the machine if it is behind a router,
and set **Advertised peer address** to the public endpoint when needed.
Use a different peer port when another local node already uses 8333.
The desktop RPC listener stays on localhost.

## Build

Install Go **1.27.4** or later, Git, and Bash. From this directory:

```sh
bash scripts/build.sh
bin/xbtd --version
```

Outputs: `bin/xbtd`, `bin/xbtctl`, `bin/xbtd-migrate`, and `bin/xbtd-wallet-signer`. The repository includes a `go.work` and
local module replacements: retain the complete checkout. These ensure the node
uses this fork's wire, script, and network implementations instead of silently
linking upstream Bitcoin implementations. The optional descriptor wallet tracks
public descriptors against the local chain.

## Desktop GUI

Double-click **xbtd Desktop**, or run `bash scripts/launch-gui.sh`.
The native black/gray GUI includes node start/stop controls, live status,
configurable options, a peer table, a live connection map, and logs.
It can monitor an existing local XBT Knots node via read-only RPC, or migrate its
validated state into an independent pruned xbtd profile without another IBD.
See the [migration guide](docs/knots-migration.md) for requirements and trust limits. Fresh installations offer mainnet storage setup. Managed
nodes start when you choose **Start xbtd node**. Regtest and testnet4 are
available in Settings, with isolated data profiles. The peer globe estimates
locations using a local IP database. Settings include
transaction relay policy controls for managed xbtd profiles.

Requires Python 3 and PyQt5 (`sudo apt install python3-pyqt5` on Debian/Raspberry
Pi OS; already installed on the development machine). Install its desktop/menu
shortcut with `python3 scripts/install-desktop.py`. The previous **xbtd — Test
Node** terminal shortcut remains available. See the [GUI guide](gui/README.md)
for options, ports, data locations, and verification instructions.

Independent nodes advertise `/xbtd:0.27.1/` to peers and through
`getnetworkinfo`. Monitoring an existing Knots node preserves its Knots identity.

## Companion software

| Software | Requirements when using xbtd |
| --- | --- |
| **DATUM** | Desktop packages include the pinned XBT gateway. Use the **DATUM** tab on a managed pruned or full archival XBT mainnet profile to configure or import mining settings. The launcher sets up authenticated local TLS RPC. See the [DATUM integration guide](docs/datum-mining.md). |
| **Shrike** | The tested Shrike binary connects through its **Bitcoin Knots** server mode. Enable descriptor wallets in xbtd and use its loopback HTTPS RPC and **User/Pass** authentication. An archival node can scan its own retained history after IBD. A pruned node can optionally read the existing local Knots watch wallet for older history. See the [Shrike connection guide](gui/README.md#connect-shrike-to-xbtd). |
| **XBT Knots** | The reference Knots build can peer with xbtd as installed. Use separate data directories and distinct ports when running both. Use the reference build and follow the [migration guide](docs/knots-migration.md) when importing a pruned chainstate. |

## DATUM mining

See the [DATUM integration guide](docs/datum-mining.md) for verified TLS RPC,
Stratum compatibility, source builds, and guarded migration handover.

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
