# Credits

- The **btcsuite developers and contributors** built btcd, the Go full node
  that xbtd is based on. [btcd](https://github.com/btcsuite/btcd)
- The **Decred developers** contributed code carried through btcd, including
  script and RPC work. The **Bitcoin Core developers** contributed the work
  inherited by Bitcoin Knots and its reference policy implementation.
  [Decred](https://github.com/decred/dcrd) · [Bitcoin Core](https://github.com/bitcoin/bitcoin)
- **Luke Dashjr and the Bitcoin Knots contributors** developed the Bitcoin
  Knots release xbtd uses as its XBT compatibility reference.
  [Bitcoin Knots v29.5.1.knots20260508](https://github.com/bitcoinknots/bitcoin/releases/tag/v29.5.1.knots20260508)
- **Jason Sopko and the Plumb contributors** developed relay-policy work
  referenced by xbtd’s Plumb filter settings. [Plumb](https://github.com/plumb-node/plumb)
- **Bitcoin Ocean, LLC, Jason Hughes, and individual contributors** developed
  the upstream DATUM Gateway. The bundled XBT build comes from **Maveth’s
  `datum_gateway-convoy` fork** at commit `7491a50`, authored by **iohzrd**,
  and includes BLAKE2b work by **Luke Dashjr and other contributors**.
- **Marek Palatinus, Pavol Rusnak, Aaron Voisine, and Sean Bowe** authored
  BIP39, which supplies the wallet’s English mnemonic word list.
  [BIP39](https://github.com/bitcoin/bips/blob/master/bip-0039.mediawiki)
- **Natural Earth** supplies the public-domain coastlines used in the desktop
  peer globe. **DB-IP** supplies the optional geolocation data users can install.
  [Natural Earth](https://www.naturalearthdata.com/) · [DB-IP](https://db-ip.com/)

Linux packages include the xbtd, Knots, and DATUM license notices and the
notices for the Go runtime and linked third-party Go modules.
