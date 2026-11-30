// Copyright (c) 2026 xbtd contributors. ISC license.

package main

import (
	"github.com/Signalarity/xbtd/blockchain"
	"github.com/btcsuite/btcd/chaincfg/v2"
)

// walletCoinbaseMaturity matches the mainnet Knots wallet policy used by
// Shrike. Older rewards keep the historical wallet threshold even after
// that threshold stops gating block validation.
func walletCoinbaseMaturity(params *chaincfg.Params, nextHeight, origin int32, tip blockchain.HeaderCtx) (int32, error) {
	if params.Name == chaincfg.MainNetParams.Name && origin < params.CoinbaseMaturityLongStart {
		return params.CoinbaseMaturityHistoricalRelease - params.CoinbaseMaturityHistoricalStart, nil
	}
	return blockchain.RequiredCoinbaseMaturity(params, nextHeight, origin, tip)
}
