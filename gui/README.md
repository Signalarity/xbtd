# xbtd Desktop

A native Linux desktop GUI for the local xbtd build. Uses Python 3 and PyQt5;
it does not require a browser, web server, cloud account, or wallet.

## Open it

Double-click **xbtd Desktop** on the desktop, or run:

```sh
bash scripts/launch-gui.sh
```

Nothing starts automatically. Click **Start node** to start the selected profile.
The default is **local regtest**, which uses test coins. No peers is normal on
an isolated regtest network. To use XBT mainnet, stop the node, choose
**Settings → Network → XBT mainnet**, save, and start. The underlying node is
still experimental; the GUI does not establish full Knots compatibility.

Use **Stop node** before changing settings. Closing the window offers to stop
its node and waits for a clean database flush. It never stops an existing Knots
node, a terminal-launched xbtd, or any other process it does not own.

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

Ports remain configurable. RPC always binds to 127.0.0.1, uses random credentials
stored in an owner-readable config, and uses TLS pinned to that profile's node
certificate. System HTTP proxies are bypassed for RPC. Only P2P listening can
be enabled on all IPv4 interfaces. Selecting that option does not configure your
router or guarantee inbound reachability.

The GUI manages only its own local child node. It is not a remote RPC client or
a wallet. Credentials are not shown in command arguments or settings JSON.

## Dependencies and verification

PyQt5 is already installed on the development computer. On Debian/Raspberry Pi OS:

```sh
sudo apt install python3-pyqt5
bash scripts/build.sh
python3 scripts/install-desktop.py
```

Settings tests:

```sh
python3 -m unittest discover -s gui -p 'test_core.py' -v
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
