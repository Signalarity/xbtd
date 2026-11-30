# Mining with DATUM and xbtd

DATUM can obtain XBT BLAKE2b block templates from an independent xbtd. A GUI
connected to an existing Knots RPC still uses Knots' templates; it is not an
independent xbtd mining node. Finish IBD or the validated pruned-state migration
before switching a production gateway.

## Verified integration

The local integration test uses a real DATUM gateway and a disposable xbtd
regtest with TLS enabled. It subscribes and authorizes a Stratum client,
receives BLAKE2b work commitments, and checks that an invalid test share is
rejected without creating a block. It does not claim to have submitted an
accepted hardware-miner share or found a mainnet block.

Two RPC compatibility fixes are included: legacy requests that omit `jsonrpc`
receive a JSON-RPC 1.0 reply, and `default_witness_commitment` contains the
complete BIP141 output script, including for coinbase-only templates.
`getblockchaininfo` now always reports `initialblockdownload` from the sync
manager. DATUM's optional `preciousblock` RPC remains unsupported; successful
`submitblock` acceptance and block validation are separate from that advisory
same-work tie preference.

## Build and test

```sh
bash scripts/build.sh
python3 scripts/build-datum.py
python3 scripts/check-datum.py
```

The DATUM build helper verifies and extracts the bundled source pinned at
`7491a5099dd5d887a027c812f71de63e0d5986a3` into a new build directory. It adds
`DATUM_RPC_CA_FILE` support to libcurl requests and preserves peer and
hostname verification. Existing gateway files and processes are unchanged.
Building requires CMake, a C compiler, pkg-config, and development libraries for
libcurl, jansson, libsodium, and libmicrohttpd. This pinned source is an XBT
DATUM fork; an unmodified Bitcoin-only gateway is not interchangeable.

Set `DATUM_RPC_CA_FILE` to the xbtd profile's `rpc.cert` when starting the new
gateway. Use `https://127.0.0.1:<xbtd RPC port>` and the profile's generated RPC
credentials in an owner-only DATUM configuration. Remove `rpccookiefile` from
that copy because xbtd uses configured credentials rather than a Knots cookie.
Never print or commit this configuration. Leave RPC bound to loopback.

Preserve the existing `datum` pool settings, reward address, worker options,
and Stratum port. No private wallet or signing operation is needed. DATUM
constructs the coinbase according to its payout/pool settings.

## Guarded handover helper

`scripts/datum-handover.py --help` describes the local coordinator. It waits for
both the complete migration report and saved managed settings, starts the new
pruned node with the original Knots as an additional peer, and checks its XBT
checkpoint, peer identity, live tip agreement, sync status, and template.
It then starts a separate canary DATUM on unused loopback ports, checking real
Stratum work and the dashboard's pool-ready state before touching the original
gateway. Original configuration and process identity are rechecked immediately
before cutover. The production gateway retains its original miner and dashboard
ports. Miners may briefly disconnect and must reconnect using their usual retry.

The coordinator saves owner-only runtime state and a rollback configuration in
its selected state directory. It restores the original Knots-backed gateway if
startup or either supervised child fails. Original Knots remains running. The
helper currently runs for the current session; it does not install a boot
service or change existing desktop/autostart shortcuts. After reboot the
original DATUM launcher still points at Knots. Do not run two copies on the same
Stratum port. A crash or power failure cannot execute the rollback handler.

Monitor `status.json`, `xbtd.log`, `canary.log`, and `datum.log` in that runtime
directory. `active` means live templates and pool connectivity passed; verify
actual hardware-miner accepted shares and hashrate on the DATUM dashboard.
A health probe supplies no hashrate. A found mainnet block is not required to
check the connection, and cannot be promised.

xbtd remains an experimental consensus port with incomplete Knots relay policy
parity. See the [compatibility matrix](compatibility/README.md) and
[pruned migration guide](knots-migration.md).

## Desktop launchers for the saved mining setup

The Linux xbtd Desktop release packages include the XBT-compatible DATUM
gateway. On Ubuntu 24.04, install the matching amd64 or arm64 package with
`sudo apt install ./xbtd-desktop_<version>_<architecture>.deb` and launch
**xbtd Desktop**. The installer pulls in the desktop and gateway runtime
libraries. A separate DATUM download is unnecessary.

Start a managed pruned XBT mainnet node and open its **DATUM** tab. Choose
**Configure DATUM** to enter your payout address, pool details and listener
settings, or **Import DATUM configuration** to carry over settings from a JSON
file. Leaving the pool host blank selects solo mining. The default miner port
is 23334 and the dashboard defaults to loopback on port 7152. Imported
settings retain their existing endpoints. Use **Start or connect DATUM** once
the node is synced. To edit a running gateway, use **Stop DATUM**, save your
changes, then start it again. Miners reconnect after the gateway comes back.

The GitHub desktop release workflow builds and installs both Linux packages
for a smoke test, then attaches them to published releases. A manual workflow
run produces downloadable build artifacts.

The development computer has two additional shortcuts:

- **xbtd Mining Node** starts or checks the imported pruned mainnet node.
- **xbtd + DATUM** starts or checks the node and gateway, then opens DATUM at
  `http://127.0.0.1:7152/`. Miners keep port 23334 and the saved pool/payout.

They use `scripts/launch-mining.py` and the working configuration under
`../build/xbtd-datum-retry/`. Existing matching processes are reused; conflicting
ports cause an error rather than stopping another node or gateway. Closing the
status terminal leaves the processes running. A restart can take time to load
and catch up; the gateway waits for node synchronization before starting.
These launchers do not change the original Knots/DATUM shortcuts or enable
boot autostart. To install the shortcuts again on this configured machine, run
`python3 scripts/install-mining-desktop.py`.
