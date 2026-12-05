# xbtd Desktop

A native Linux desktop GUI for the local xbtd build. Uses Python 3 and PyQt5;
it does not require a browser, web server, or cloud account.

## Open it

Double-click **xbtd Desktop** on the desktop, or run:

```sh
bash scripts/launch-gui.sh
```

On this workstation, the **Node profile** selector switches between **Mining
node · Pruned** and **Archival node · Full history**. Both running nodes keep independent chain data and wallet
profiles. The mining and archival shortcuts select their corresponding
profile in the same Desktop window.

## Run an independent xbtd node

Launch with `scripts/launch-gui.sh --state-dir /path/to/state` to configure a
separate node. Fresh installations default to local regtest. Select the network and settings,
then click **Start xbtd node**. Local regtest uses test coins and can run without
peers.

xbtd needs its own database. To reuse a completed, pruned Knots IBD, use the
separate [migration command](../docs/knots-migration.md). Open the resulting
managed profile in xbtd Desktop after migration. The importer preserves the
source Knots data and inherits its historical validation.

Use **Stop xbtd node** before changing its options. Closing the window offers
to stop the GUI-owned child and waits for a clean database flush. The saved
mining and archival profiles can be monitored while their external xbtd
processes continue running.

## Browser-managed node

Run the following from a source checkout with a built node.

```sh
python3 gui/web_dashboard.py --managed
```

Open `http://127.0.0.1:8787` and choose **Pruned** or **Full archival**.
The browser app starts its own node, shows sync and peer status, and provides
start, stop, and log controls. Open **Peer settings** during setup to choose a
different peer port or enable inbound connections. The web interface and node
RPC both stay on loopback.

This mode uses a dedicated state directory. Use `--settings-file` to specify
a new location if running a separate instance. Once a profile is created,
keep its storage mode with its database. A fresh profile is required to regain
history that a pruned node discarded. The command without `--managed` continues
to provide read-only monitoring for an existing managed profile.

### Browser simulation

Run `python3 gui/web_dashboard.py --simulate /path/to/archive/node-settings.json --port 8789`
to open a full archival demo backed by the reference node's live tip, peer
list, and recent block cards in Activity. An optional local `--geoip-db` adds
peer locations. The demo starts with empty wallets. Use **Wallet → Open sample
wallet** to try receiving, spending selected outputs, and checking coinbase
maturity. Node and service controls, settings, wallet data, and transaction
relay affect only in-memory simulation state. The reference node is queried
through loopback and receives read-only RPC calls.

## Dashboard visuals

**Activity** shows the inbound connection and XBT proof funnel, a sync timeline
with UTXO cache writes and observed RPC timeouts, peer-to-node block relay
timings, the locally retained block
range, a clickable recent-block strip, and mempool transaction counts by fee
rate. The block strip checks at most every 15 seconds while Activity is
visible, and caches up to six recent blocks. Fee bands refresh at most every
30 seconds and pause above 4,000 transactions to bound RPC work.

**Wallet → Maturity timeline** groups immature coinbase payouts by the
earliest block they can be spent under the wallet’s policy. **Node map**
can show traffic pulses and highlights the active sync peer with a blue ring.
**DATUM** shows recent observed changes in mining jobs and share counters.

## DATUM and node restart

The mining and archival dashboards show the gateway’s pool connection in
the header. The **DATUM** tab refreshes every five seconds and includes
hashrate, Stratum connections and subscriptions, local and pool shares,
job height, and gateway uptime. Solo mode appears as **Not connected** to
a pool, with **Non-Pooled Mode** in the DATUM status field.

**Restart node** is available for the managed node and the saved mining and
archival monitors. The gateway runs separately during a mining node restart.

**Mining Recorder** records the selected node's tip changes, DATUM jobs,
miner connection counts, and share counter changes while the dashboard is
open. Select a timeline row for block relay timing, job creation time, or
mempool samples on either side of a tip change. Pool rejection codes appear
when the gateway logs them. The profile keeps its latest 10,000 events
locally in SQLite and displays the most recent 300. Five-second polling can
miss short-lived jobs and connection changes.
The tab shows network and DATUM job difficulty and the configured payout.
A gateway-reported block find displays its hash immediately and gains its
height and active chain status when the local node verifies it.

**DATUM → Coinbaser** shows the active template's payout outputs.
**DATUM → Miners** shows each connected worker's share-based hashrate and
estimate age. The miner name is the part of the DATUM username after the
first period. Per-machine telemetry uses the xbtd DATUM build's read-only
loopback endpoint.

## Archival node and initial sync

An unpruned mainnet profile keeps the block history from genesis. Set its prune
target to zero and use an empty, separate data directory on a drive with room
for the full chain. A pruned database cannot supply its removed blocks by
changing the prune setting.

On this workstation, **xbtd Archival Node** starts the separate user service
and opens its dashboard. Closing the dashboard leaves the sync running. The
status bar shows progress against a local chain reference. The ETA starts
after the dashboard has sampled recent validation work, pauses when block
progress stalls, and changes as block sizes and validation rates change.

### Electrum server

Build the pinned XBT-aware electrs backend with `scripts/build-electrum.sh`
from the xbtd checkout. Then choose **Archival node · Full history → Electrum**
and click **Start server**. The service waits for the archive to catch up,
then builds a separate wallet index beside the archive's data on its drive.
The tab shows service status, index height and logs. Closing the desktop
leaves the service running. **Stop server** pauses indexing and keeps the index.

When the tab reports **Ready for local wallets**, set an XBT-aware wallet's
private Electrum endpoint to **tcp://127.0.0.1:50001** on this machine. The
listener is bound to loopback. The archival node's pinned HTTPS RPC connection
is handled internally by the service.

## Tabs

- **Overview:** validated block height, peer count, mempool transaction count,
  received/sent traffic, best-block hash, median block time, and process uptime.
  Sync comparisons use peer-reported heights. Missing information is shown as
  unknown; equal local headers/blocks is never presented as proof of full sync.
- **Peers:** live peer addresses, direction, client, reported height, latency,
  transport, recent receive rate, BLAKE2b service advertisement, ban score, and
  sync-peer role. During archival IBD, select an eligible connected archival
  peer and click **Use selected peer for sync**. xbtd drops the old sync
  connection and requests blocks from the selected peer. Automatic fallback
  still applies if that peer stalls or disconnects. Idle peers have little
  traffic, so compare their rates after selecting them as the source.
- **Node map:** a character-art globe with two hemispheres and approximate
  peer locations. Gold markers are outbound and mint markers are inbound.
  Click a marker for peer details. Drag to pan, scroll to zoom, and choose
  **Fit map** to reset. Peers without a location remain in the peer table.
- **Settings:** managed node configuration and transaction policy. The spam
  filters cover nonstandard transactions, replacement transactions (RBF),
  and blocks-only relay. **xbtd Mining Node** saves these filters to the mining
  profile for its next start. Blocks-only relay reduces the transactions
  available for local mining templates.
- **Logs:** the latest 2,000 lines of node console output. Full node log files
  are under the selected profile's logs folder.

Pruning must be zero (disabled) or at least 1536 MiB, and cannot be combined with
transaction indexing. Some changes to existing database indexes can require
additional node maintenance. Startup errors appear in Logs.

## Descriptor wallet

Build xbtd from this checkout, then enable **Settings → Enable local descriptor
wallets** and start a managed node. For a command-line node the equivalent
option is `--descriptorwallets`. Wallet RPC is restricted to authenticated
loopback connections. Use regtest to try the feature without real funds.

### Local wallet and signing

**Create wallet** generates an English 12-word [BIP39 recovery phrase](https://github.com/bitcoin/bips/blob/master/bip-0039.mediawiki) and uses the first [BIP84 native SegWit account](https://github.com/bitcoin/bips/blob/master/bip-0084.mediawiki). **Open from seed phrase** restores that account using an English recovery phrase and the earliest wallet birthday. The local password encrypts the seed file in the node profile’s `desktop-keys` directory. Recovery uses an empty BIP39 passphrase.

Use **Open wallet…** to see saved node wallets and local encrypted wallets for
the current node profile. Each open wallet has its own tab. Closing a wallet
tab keeps the wallet saved on disk. **Open from seed phrase** restores a BIP84
wallet into a new tab. For a Shrike wallet held in a separate profile, use the
seed phrase for local signing or import its public descriptor for watch-only
tracking. **New receive address** issues an address and **Show QR** displays its payment URI. Transaction history groups entries by transaction ID and shows amounts and confirmation status. Double-click a row for details.
**Unspent outputs** shows each output’s amount, outpoint, source, and status.
Pending outputs are still in the mempool. Coinbase payouts show their
confirmation count and maturity threshold. Mainnet wallet balances and
coin selection follow the same Knots wallet policy as Shrike.

Use **Prepare send**, review the recipient, amount and fee, then select **Sign locally**. Enter the local password and confirm relay. The desktop signer signs with XBT replay protection. The node receives public descriptors and signed transactions. Local wallet creation and signing require the built `xbtd-wallet-signer` and Python’s `cryptography` package. Receive QR codes require Python’s `qrcode` package.

### Choose inputs and export a hardware signing QR

In **Wallet → Unspent outputs**, check the outputs you want to use and click
**Send selected**. The transaction uses those exact inputs. The node checks
that they still qualify and that their value covers the amount and fee.
Choose **Max** to send the selected total minus the fee as a single payment.
Review the exact amount and fee before signing.
**Address reuse** flags addresses paid by multiple distinct outputs in the
wallet’s available history and unspent output data.

For an existing watch-only BIP84 wallet, **Add seed phrase** enables local
signing when the seed matches its public descriptors. The wallet keeps its
existing history and descriptors. The encrypted seed is stored on this device.

In the transaction review, **Show PSBT QR** displays a BBQr signing request.
Larger PSBTs animate through numbered frames. Use a BBQr-capable hardware
wallet that supports XBT replay protection. Return the signed PSBT or signed
transaction hex through **Relay signed transaction** and review it before relay.

### Scan a payment QR

In **Wallet → Prepare send**, click **Scan QR** next to the destination address.
Select your camera and hold a payment QR in front of it. The scanner fills in
the destination and any requested amount for review. Use an XBT payment
address or a [`bitcoin:` payment URI](https://bips.dev/21/).

Camera scanning uses a Linux Video4Linux2 camera, FFmpeg, Pillow, and the
Python `zxing-cpp` package. It processes video locally and releases the camera
when the scan window closes.

### Watch-only wallets and external signing

Select the watch-only wallet in the **Wallet** tab and import a checksummed public native SegWit descriptor
(`wpkh([fingerprint/path]xpub…/0/*)#checksum`, or a testnet `tpub` on regtest).
The import also accepts BIP84 account xpub/zpub keys, standard receive/change
multipath descriptors, and a single address. A supplied checksum is verified.
A bare account key imports both branches. For an existing account with separate
descriptors, import the change descriptor too. Enter the earliest wallet
birthday and a range that covers existing addresses. **New receive address**
advances the saved index. **Refresh** updates balances and history from the node.
Verify receive addresses against the signing device.

Keep your external signing wallet and its backups. To spend, construct and sign the
transaction using **Prepare send** and an imported change descriptor. Copy the
PSBT to an XBT signer that supports UnifiedSighash. Paste the signed PSBT or
transaction hex into **Relay signed transaction** and review the outputs and fee.
The relay dialog accepts replay-protected spends of confirmed P2WPKH outputs
tracked by this wallet.

### Connect Shrike to xbtd

In Shrike, select **Settings → Server → Bitcoin Knots** and use
`https://127.0.0.1:<xbtd RPC port>` with **User/Pass** authentication from the
managed profile's `xbtd.conf`. The RPC port is displayed in xbtd Desktop.
Compare the certificate presented by Shrike with the profile's `rpc.cert`
when connecting. Select the same network in both applications. Shrike creates
its own watch wallet through xbtd's wallet RPCs, and Shrike or its hardware
signer retains the keys. Use a single-signature native SegWit wallet for this
implementation.

The tested Shrike 2.5.6-blake2b.2 build can misparse an HTTPS URL in the Host
field. A null-server error or an HTTP 400 on an HTTPS-only port can indicate
that the saved server address is empty or uses `http://`. On Linux, close Shrike
and back up its `config` file (normally `~/.shrike/config`) before correcting
`coreServer` to the full HTTPS URL. Keep the backup private because the profile
may contain RPC credentials. Verify xbtd's certificate when reconnecting.

For a pruned xbtd profile, an optional `--shrikehistorycookie` can supply the
existing local Knots Cormorant watch wallet's history from loopback port 8332.
The bridge reads public descriptors, wallet transactions and wallet history.
New descriptor imports are handled by Knots directly. xbtd still serves chain
data, mempool data and broadcast requests. This mode requires both nodes to run.

Historical scans require readable block data. If a wallet birthday predates
the retained history of a pruned node, use an unpruned profile with the
required blocks for transaction history. Known unspent outpoints can be recovered
with the wallet-scoped `xbtd_walletrecover` RPC. xbtd checks each candidate
against its validated UTXO set and imported descriptors. Recovered outputs count
toward the balance while unspent. Preparing a PSBT in xbtd requires the funding
transaction, so older pruned outputs may require the external signing wallet. “Now” scans only from the current tip and is intended for
new accounts. Rescans read blocks directly and may be slow on a large
unpruned chain.

## Profiles and RPC

Settings: `../build/xbtd-gui/settings.json`, relative to the repository.
Default profiles: `../build/xbtd-gui/profiles/<network>/`.
A new GUI profile is separate from both the earlier terminal launcher and your
Knots data. Foreign existing profile data is refused rather than overwritten.
A profile lock prevents two GUIs from controlling the same profile at once.

| Profile | Default peer port | Default RPC port |
| --- | --- | --- |
| Local regtest | 28445 | 28446 |
| XBT mainnet | 8333 | 28336 |
| XBT testnet4 | 28545 | 28546 |

These are managed-node ports. Existing Knots uses its own RPC port (normally
8332 on mainnet), configured separately under **Knots local RPC port**.

Managed-node ports remain configurable. Its RPC binds to 127.0.0.1, uses random credentials
stored in an owner-readable config, and uses TLS pinned to that profile's node
certificate. System HTTP proxies are bypassed for RPC. Only P2P listening can
be enabled on all IPv4 interfaces. Selecting that option does not configure your
router or guarantee inbound reachability.

The GUI manages only its own local child node or monitors an existing local
Knots node read-only. It does not connect to remote RPC hosts and is not a
wallet. Credentials are not shown in command arguments or settings JSON.

## Dependencies and verification

PyQt5 is already installed on the development computer. On Debian/Raspberry Pi OS:

```sh
sudo apt install python3-pyqt5
bash scripts/build.sh
python3 scripts/install-desktop.py
```

Peer locations are looked up locally. To enable the globe on another installation,
download the [DB-IP City Lite](https://db-ip.com/db/download/ip-to-city-lite)
MMDB database, decompress it as `../build/xbtd-gui/geoip/dbip-city.mmdb`, and
install the Python `maxminddb` package for the GUI interpreter. A local install
using `python3 -m pip install --target ../build/xbtd-gui/geoip/vendor maxminddb`
works too. The globe uses [Natural Earth](https://www.naturalearthdata.com/)
public-domain coastlines.

Settings tests:

```sh
python3 -m unittest discover -s gui -p 'test_*.py' -v
```

Full GUI smoke test using official XBT Knots binaries and temporary regtest nodes:

```sh
python3 scripts/check-gui.py --knots-bin /path/to/knots/bin
```

It verifies TLS RPC, real sync across BLAKE2b activation, actual connected peer
rendering/selection, stale-data clearing after RPC loss, persistence of settings
and chain data, stop controls, and graceful shutdown on window close. It saves
screenshots and a test report in `../build/xbtd-gui-artifacts`. No mainnet funds
or existing node directories are used. The GitHub workflow runs the standard
library settings tests; the real-node Qt smoke test is local and requires the
reference binaries.

To verify legacy settings open as xbtd-only without attaching to a node:

```sh
python3 scripts/check-existing-gui.py
```
