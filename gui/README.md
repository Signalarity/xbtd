# xbtd Desktop

A native Linux desktop GUI for the local xbtd build. Uses Python 3 and PyQt5;
it does not require a browser, web server, cloud account, or wallet.

## Open it

Double-click **xbtd Desktop** on the desktop, or run:

```sh
bash scripts/launch-gui.sh
```

## Reuse an existing Knots node — no second IBD

Choose **Settings → Node backend → Existing Knots node**, select the network,
and enter the Knots data folder and local RPC port (mainnet normally 8332).
Save, then choose **Connect to Knots**. The current development desktop is
already configured to reconnect to the existing XBT Knots node when opened.
The **Automatically reconnect** checkbox controls this behavior.

This mode uses Knots’ existing validated chain, mempool, traffic, and peers via
read-only local RPC. It starts no xbtd process, creates no chain database, and
does not edit Knots settings. **Disconnect** and closing the window leave Knots
running. The map identifies the center node as **Knots**. Node configuration
options are disabled while using an external node; they do not configure Knots.

Authentication uses the existing `.cookie` in the selected Knots data folder
(or its network subfolder). Cookies are re-read for normal node restarts and
are never copied into GUI settings, command arguments, or logs. This adapter
accepts only loopback HTTP at 127.0.0.1, bypasses HTTP proxies, refuses redirects,
and permits a small allowlist of read-only methods. Wallet methods and `stop`
are not permitted. Mainnet attachment verifies the XBT fork checkpoint at
height 961640, even when the connected node is pruned. A BTC node or wrong
network is refused. A node below that height cannot yet be verified as XBT.

## Run an independent xbtd node

Choose **Managed xbtd** as the backend. Fresh installations default to managed
local regtest; click **Start xbtd node** to start it. Local regtest uses test
coins, and no peers is normal when isolated. Other networks can be selected in
Settings, but xbtd remains experimental.

Managed xbtd needs its own database. To reuse a completed, pruned Knots IBD,
connect in Existing Knots mode and choose **Migrate to pruned xbtd…**. Check the
source and available space, then create a new profile. Once complete, choose
**Use migrated profile**, review Settings, and click Start. Knots remains running
and its original files are preserved. The migration inherits its historical
validation; see the [migration guide](../docs/knots-migration.md). Never point
xbtd directly at Knots’ database files.

Use **Stop xbtd node** before changing its options. Closing the window offers
to stop the GUI-owned child and waits for a clean database flush. It never stops
an existing Knots node, a terminal-launched xbtd, or another process it does not
own. Nothing starts a managed node automatically.

## Tabs

- **Overview:** validated block height, peer count, mempool transaction count,
  received/sent traffic, best-block hash, median block time, and process uptime.
  Sync comparisons use peer-reported heights. Missing information is shown as
  unknown; equal local headers/blocks is never presented as proof of full sync.
- **Peers:** live peer addresses, direction, client, reported height, latency,
  transport, traffic, BLAKE2b service advertisement, ban score, and sync-peer role.
- **Node map:** your node in the center, connected peers around it, and arrows
  for connection direction. Click a peer to inspect it. Drag to pan, scroll to
  zoom, and choose Fit map to reset. At most 120 peers are drawn; the table
  retains all connected peers. This is a connection topology, not a world map.
  Remote-to-remote links and geographic positions are unknown. No IP addresses
  are sent to a geolocation service.
- **Settings:** network, data root, P2P/RPC ports, maximum peers, UTXO cache,
  pruning, transaction indexing, listening interface, DNS discovery, blocks-only
  relay, v2 transport, replacement policy, SOCKS5 proxy, explicit/connect-only
  peers, logging, and dashboard refresh interval.
- **Logs:** the latest 2,000 lines of node console output. Full node log files
  are under the selected profile's logs folder.

Pruning must be zero (disabled) or at least 1536 MiB, and cannot be combined with
transaction indexing. Some changes to existing database indexes can require
additional node maintenance; startup errors appear in Logs. No consensus rules,
checkpoints, private keys, seed phrases, or signing options are exposed.

## Profiles and RPC

Settings: `../build/xbtd-gui/settings.json`, relative to the repository.
Default profiles: `../build/xbtd-gui/profiles/<network>/`.
A new GUI profile is separate from both the earlier terminal launcher and your
Knots data. Foreign existing profile data is refused rather than overwritten.
A profile lock prevents two GUIs from controlling the same profile at once.

| Profile | Default peer port | Default RPC port |
| --- | --- | --- |
| Local regtest | 28445 | 28446 |
| XBT mainnet | 28333 | 28336 |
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

Existing-node verification (requires a running local Knots node and existing
mode selected in GUI settings):

```sh
python3 scripts/check-existing-gui.py
```

This verifies checkpoint/chain and live peer rendering, asserts no child process
was started, and confirms Knots remains available after GUI close. The separate
regtest smoke test also exercises existing-node disconnect/close without
stopping its temporary Knots reference node. Settings tests reject wrong-chain
checkpoints, wrong networks, and disallowed mutation/wallet RPC methods.
