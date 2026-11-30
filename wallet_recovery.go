// Copyright (c) 2026 xbtd contributors. ISC license.

package main

import (
	"errors"
	"fmt"

	"github.com/btcsuite/btcd/wire/v2"
)

// recoverWalletOutputs records references to confirmed outputs whose funding
// blocks may have been pruned. Values, scripts and heights come from xbtd's
// validated chainstate. An outpoint supplied by a client is only a lookup hint.
func (s *rpcServer) recoverWalletOutputs(state *walletState, refs []string) (int, error) {
	if len(refs) == 0 || len(refs) > 10000 || len(state.Descriptors) == 0 {
		return 0, errors.New("supply 1–10,000 outpoints for a wallet with public descriptors")
	}
	scripts, _, err := s.walletScripts(state.Descriptors)
	if err != nil {
		return 0, err
	}
	tip := s.cfg.Chain.BestSnapshot().Hash
	recovered := cloneWalletMap(state.Recovered)
	for _, ref := range refs {
		out, err := wire.NewOutPointFromString(ref)
		if err != nil {
			return 0, errors.New("invalid outpoint; use transaction ID and output index")
		}
		coin, err := s.cfg.Chain.FetchUtxoEntry(*out)
		if err != nil {
			return 0, err
		}
		if coin == nil || coin.IsSpent() {
			return 0, errors.New("a supplied output is spent or absent from xbtd's UTXO set")
		}
		matches := scripts[string(coin.PkScript())]
		if len(matches) == 0 {
			return 0, errors.New("a supplied output does not match this wallet's imported descriptors")
		}
		recovered[out.String()] = walletCredit{
			Address: matches[0].address, Desc: matches[0].desc, Index: matches[0].index,
			TxID: out.Hash.String(), Vout: out.Index, Value: coin.Amount(),
			Height: coin.BlockHeight(), Coinbase: coin.IsCoinBase(),
		}
	}
	if s.cfg.Chain.BestSnapshot().Hash != tip {
		return 0, errors.New("chain changed while verifying outputs; retry")
	}
	if len(recovered) > 10000 {
		return 0, errors.New("wallet recovery limit is 10,000 outpoints")
	}
	state.Recovered = recovered
	return len(recovered), nil
}

// addLiveRecoveredOutputs adds recovered credits to a transient wallet view.
// Revalidating against chainstate excludes coins spent after recovery and coins
// detached by a reorganization. No transaction history is synthesized.
func (s *rpcServer) addLiveRecoveredOutputs(state *walletState) error {
	if len(state.Recovered) == 0 {
		return nil
	}
	tip := s.cfg.Chain.BestSnapshot().Hash
	if state.Tip != tip.String() {
		return errors.New("chain changed while reading recovered outputs; retry")
	}
	for key, saved := range state.Recovered {
		if _, exists := state.Credits[key]; exists {
			continue
		}
		out, err := wire.NewOutPointFromString(key)
		if err != nil {
			return fmt.Errorf("invalid saved wallet recovery outpoint: %w", err)
		}
		coin, err := s.cfg.Chain.FetchUtxoEntry(*out)
		if err != nil {
			return err
		}
		if coin == nil || coin.IsSpent() {
			continue
		}
		// The same transaction ID and output index commit to this
		// output's value and script. Its height can change across a reorg.
		saved.Height = coin.BlockHeight()
		saved.Value = coin.Amount()
		saved.Coinbase = coin.IsCoinBase()
		state.Credits[key] = saved
	}
	if s.cfg.Chain.BestSnapshot().Hash != tip {
		return errors.New("chain changed while reading recovered outputs; retry")
	}
	return nil
}
