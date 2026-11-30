# xbtd Desktop preview

xbtd is an experimental independent Go node for Bitcoin BLAKE2b (XBT).
This preview includes the native desktop, the descriptor wallet and signer,
the pruned Knots migration tool, and a bundled XBT-compatible DATUM gateway.
Ubuntu 24.04 packages are built for AMD64 and ARM64.

- On first launch, choose pruned or full archival storage for XBT mainnet and
  select a data folder. Pruned mode starts with a 2048 MiB target. Advanced
  settings opens the existing setup for test networks and local Knots.
- View inbound and outbound peers separately, including XBT proof status for
  inbound peers. Activity shows the discovery funnel, sync and cache-write
  timeline, and recent block relay observations.
- Run a managed pruned or archival node, or attach to an existing XBT Knots
  instance over read-only local RPC. A validated pruned Knots import can seed a
  managed xbtd profile.
- Configure solo or pooled DATUM mining in Desktop or import existing gateway
  settings. The package includes the gateway and verifies local RPC over TLS.
- Open a read-only browser view of sync, peers, DATUM jobs and shares, and
  loaded-wallet balances and recent transactions with `xbtd-web-dashboard`.
- Review confirmed, pending, immature, and total wallet balances. Local wallet
  keys are encrypted on disk when the Desktop wallet is used.

Mainnet header verification, a pruned migration, actual XBT inbound proofs, and
DATUM mining have been observed. A full independent mainnet IBD and complete
Knots and Plumb relay-policy parity are still unverified. Peer GeoIP requires
an optional local database. See the [compatibility matrix](../docs/compatibility/README.md)
and [installation instructions](../README.md#install-xbtd-desktop).

## Credits

Thanks to the btcsuite contributors for btcd, Luke Dashjr and the Bitcoin
Knots contributors for the XBT reference implementation, and Bitcoin Ocean,
LLC, Jason Hughes, and the DATUM contributors for the gateway. This preview
bundles the XBT gateway from Maveth’s fork at commit `7491a50`, authored by
iohzrd. [Project credits](../CREDITS.md)

The credits also cover the Bitcoin Core and Decred developers, Jason Sopko
and the Plumb contributors, the BIP39 authors, and the desktop map data.

## Release workflow

Run **xbtd Desktop packages** manually on the intended branch before publishing.
It builds, installs, and smoke-tests both packages, including a disposable
TLS and Stratum session. Once those jobs pass, use these preview notes on the
GitHub release and mark it as a pre-release. The release workflow attaches the
two packages and their SHA-256 files after publication.
