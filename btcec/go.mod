module github.com/btcsuite/btcd/btcec/v2

go 1.26.10

require (
	github.com/btcsuite/btcd/chainhash/v2 v2.0.0
	github.com/davecgh/go-spew v1.1.1
	github.com/decred/dcrd/dcrec/secp256k1/v4 v4.4.1
	github.com/stretchr/testify v1.12.1
)

require (
	github.com/decred/dcrd/crypto/blake256 v1.1.0 // indirect
	go.yaml.in/yaml/v3 v3.0.5 // indirect
)

// xbtd: always use the consensus-sensitive modules from this checkout.
replace (
	github.com/btcsuite/btcd/btcutil/v2 => ../btcutil
	github.com/btcsuite/btcd/chaincfg/v2 => ../chaincfg
	github.com/btcsuite/btcd/psbt/v2 => ../psbt
	github.com/btcsuite/btcd/address/v2 => ../address
	github.com/btcsuite/btcd/wire/v2 => ../wire
	github.com/btcsuite/btcd/txscript/v2 => ../txscript
	github.com/btcsuite/btcd/chainhash/v2 => ../chainhash
	github.com/btcsuite/btcd/v2transport => ../v2transport
	github.com/Signalarity/xbtd => ..
)
