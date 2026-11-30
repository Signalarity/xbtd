package main

import (
	"testing"

	"github.com/Signalarity/xbtd/blockchain"
	"github.com/btcsuite/btcd/chaincfg/v2"
)

func TestWalletCoinbaseMaturity(t *testing.T) {
	const next, origin = 983981, 979854
	mainnet := &chaincfg.MainNetParams
	wallet, err := walletCoinbaseMaturity(mainnet, next, origin, nil)
	if err != nil || wallet != 6480 {
		t.Fatalf("mainnet wallet maturity = %d, %v; want 6480", wallet, err)
	}
	consensus, err := blockchain.RequiredCoinbaseMaturity(mainnet, next, origin, nil)
	if err != nil || consensus != 100 {
		t.Fatalf("mainnet block maturity = %d, %v; want 100", consensus, err)
	}
	if _, err := walletCoinbaseMaturity(mainnet, next, 979919, nil); err == nil {
		t.Fatal("covered reward must use the candidate chain to evaluate the expiry")
	}
	regtest, err := walletCoinbaseMaturity(&chaincfg.RegressionNetParams, 101, 1, nil)
	if err != nil || regtest != 100 {
		t.Fatalf("regtest wallet maturity = %d, %v; want 100", regtest, err)
	}
}
