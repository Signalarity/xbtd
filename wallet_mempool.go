// Copyright (c) 2026 xbtd contributors. ISC license.

package main

import (
	"encoding/json"

	"github.com/Signalarity/xbtd/mempool"
	"github.com/btcsuite/btcd/btcutil/v2"
	"github.com/btcsuite/btcd/chainhash/v2"
)

type walletMempoolEntry struct {
	VSize        int64             `json:"vsize"`
	AncestorSize int64             `json:"ancestorsize"`
	Fees         walletMempoolFees `json:"fees"`
}

type walletMempoolFees struct {
	Base     float64 `json:"base"`
	Ancestor float64 `json:"ancestor"`
}

func mempoolWalletEntry(tx *mempool.TxDesc, pool map[chainhash.Hash]*mempool.TxDesc) walletMempoolEntry {
	result := walletMempoolEntry{VSize: mempool.GetTxVirtualSize(tx.Tx)}
	result.Fees.Base = btcutil.Amount(tx.Fee).ToBTC()
	visited := make(map[chainhash.Hash]bool)
	var totalFee btcutil.Amount
	pending := []chainhash.Hash{*tx.Tx.Hash()}
	for len(pending) > 0 {
		index := len(pending) - 1
		hash := pending[index]
		pending = pending[:index]
		parent := pool[hash]
		if visited[hash] || parent == nil {
			continue
		}
		visited[hash] = true
		result.AncestorSize += mempool.GetTxVirtualSize(parent.Tx)
		totalFee += btcutil.Amount(parent.Fee)
		for _, input := range parent.Tx.MsgTx().TxIn {
			pending = append(pending, input.PreviousOutPoint.Hash)
		}
	}
	result.Fees.Ancestor = totalFee.ToBTC()
	return result
}

func (s *rpcServer) walletMempoolResponse(method string, params []json.RawMessage) (any, error) {
	descs := s.cfg.TxMemPool.TxDescs()
	if method == "getrawmempool" {
		var verbose bool
		if !walletParam(params, 0, &verbose) || !verbose {
			ids := make([]string, 0, len(descs))
			for _, desc := range descs {
				ids = append(ids, desc.Tx.Hash().String())
			}
			return ids, nil
		}
	}
	snapshot := make(map[chainhash.Hash]*mempool.TxDesc, len(descs))
	for _, desc := range descs {
		snapshot[*desc.Tx.Hash()] = desc
	}
	if method == "getmempoolentry" {
		var id string
		if !walletParam(params, 0, &id) || len(id) != chainhash.MaxHashStringSize {
			return nil, walletError(-8, "a transaction ID is required")
		}
		hash, err := chainhash.NewHashFromStr(id)
		if err != nil {
			return nil, walletError(-8, "invalid transaction ID")
		}
		desc := snapshot[*hash]
		if desc == nil {
			return nil, walletError(-5, "Transaction not in mempool")
		}
		return mempoolWalletEntry(desc, snapshot), nil
	}
	result := make(map[string]walletMempoolEntry, len(snapshot))
	for hash, desc := range snapshot {
		result[hash.String()] = mempoolWalletEntry(desc, snapshot)
	}
	return result, nil
}
