module github.com/btcsuite/btcd/chaincfg/v2

go 1.26.10

require (
	github.com/btcsuite/btcd/chainhash/v2 v2.0.0
	github.com/btcsuite/btcd/wire/v2 v2.0.0
	github.com/davecgh/go-spew v1.1.1
	github.com/stretchr/testify v1.12.1
)

require (
	go.yaml.in/yaml/v3 v3.0.5 // indirect
	golang.org/x/crypto v0.57.0 // indirect
	golang.org/x/sys v0.48.0 // indirect
)

// xbtd: always use the consensus-sensitive modules from this checkout.
replace (
	github.com/btcsuite/btcd/btcutil/v2 => ../btcutil
	github.com/btcsuite/btcd/btcec/v2 => ../btcec
	github.com/btcsuite/btcd/psbt/v2 => ../psbt
	github.com/btcsuite/btcd/address/v2 => ../address
	github.com/btcsuite/btcd/wire/v2 => ../wire
	github.com/btcsuite/btcd/txscript/v2 => ../txscript
	github.com/btcsuite/btcd/chainhash/v2 => ../chainhash
	github.com/btcsuite/btcd/v2transport => ../v2transport
	github.com/Signalarity/xbtd => ..
)
