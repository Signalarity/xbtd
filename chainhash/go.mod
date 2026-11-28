module github.com/btcsuite/btcd/chainhash/v2

go 1.26.10

// xbtd: always use the consensus-sensitive modules from this checkout.
replace (
	github.com/btcsuite/btcd/btcutil/v2 => ../btcutil
	github.com/btcsuite/btcd/btcec/v2 => ../btcec
	github.com/btcsuite/btcd/chaincfg/v2 => ../chaincfg
	github.com/btcsuite/btcd/psbt/v2 => ../psbt
	github.com/btcsuite/btcd/address/v2 => ../address
	github.com/btcsuite/btcd/wire/v2 => ../wire
	github.com/btcsuite/btcd/txscript/v2 => ../txscript
	github.com/btcsuite/btcd/v2transport => ../v2transport
	github.com/Signalarity/xbtd => ..
)
