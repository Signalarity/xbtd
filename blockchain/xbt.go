// Copyright (c) 2026 xbtd contributors. ISC license.
package blockchain

import (
	"bytes"
	"fmt"
	"github.com/btcsuite/btcd/btcutil/v2"
	"github.com/btcsuite/btcd/chaincfg/v2"
	"github.com/btcsuite/btcd/txscript/v2"
	"github.com/btcsuite/btcd/wire/v2"
	"time"
)

// TipContext returns immutable ancestry for policy validation. Never reuse another chain's context.
func (b *BlockChain) TipContext() HeaderCtx {
	b.chainLock.RLock()
	defer b.chainLock.RUnlock()
	return b.bestChain.Tip()
}
func RequiredCoinbaseMaturity(p *chaincfg.Params, spend, origin int32, parent HeaderCtx) (int32, error) {
	required := int32(p.CoinbaseMaturity)
	if p.CoinbaseMaturityHistoricalStart > 0 && spend >= p.CoinbaseMaturityHistoricalStart && spend < p.CoinbaseMaturityHistoricalRelease && origin >= p.CoinbaseMaturityHistoricalStart {
		required = p.CoinbaseMaturityHistoricalRelease - p.CoinbaseMaturityHistoricalStart
	}
	if p.CoinbaseMaturityLongStart > 0 && spend >= p.CoinbaseMaturityLongEnforce && (p.CoinbaseMaturityUntilRDTS || p.CoinbaseMaturityLongRelease == 0 || spend < p.CoinbaseMaturityLongRelease) && origin >= p.CoinbaseMaturityLongStart {
		depth := p.CoinbaseMaturityLong
		if p.CoinbaseMaturityUntilRDTS {
			if parent == nil || parent.Height() != spend-1 {
				return 0, fmt.Errorf("XBT maturity requires candidate-chain ancestry")
			}
			ancestor := parent.RelativeAncestorCtx(parent.Height() - origin + 1)
			if ancestor == nil {
				return 0, fmt.Errorf("missing XBT coinbase parent")
			}
			if CalcPastMedianTime(ancestor).Unix() >= p.RdtsExpiryTime {
				depth = int32(p.CoinbaseMaturity)
			}
		}
		if depth > required {
			required = depth
		}
	}
	return required, nil
}
func CheckXBTOutputs(tx *wire.MsgTx) error {
	for _, out := range tx.TxOut {
		limit := 34
		if len(out.PkScript) > 0 && out.PkScript[0] == txscript.OP_RETURN {
			limit = 83
		}
		if len(out.PkScript) > limit {
			return ruleError(ErrScriptValidation, "bad-txns-vout-script-toolarge")
		}
	}
	return nil
}
func checkXBTHeader(h *wire.BlockHeader, parent HeaderCtx, p *chaincfg.Params) error {
	height := parent.Height() + 1
	if h.HeaderV2 != p.Blake2bActive(height) {
		return ruleError(ErrBlockVersionTooOld, "XBT proof-of-work header version disagrees with activation height")
	}
	if h.HeaderV2 && h.XBT.Height != height {
		return ruleError(ErrBlockVersionTooOld, "bad-header-height")
	}
	if !h.HeaderV2 && h.XBT != (wire.XBTHeader{}) {
		return ruleError(ErrBlockVersionTooOld, "v1 header has v2-only fields")
	}
	return nil
}
func checkXBTBlock(block *btcutil.Block, parent HeaderCtx, p *chaincfg.Params) error {
	height := parent.Height() + 1
	msg := block.MsgBlock()
	if p.Blake2bActive(height) && height == p.Blake2bHeight && !bytes.Contains(msg.Transactions[0].TxIn[0].SignatureScript, []byte(p.Blake2bHeadline)) {
		return ruleError(ErrBadCoinbaseScriptLen, "bad-headline")
	}
	if p.ReducedDataActive(height, CalcPastMedianTime(parent).Unix()) {
		if GetBlockWeight(block) > 800000 {
			return ruleError(ErrBlockWeightTooHigh, "bad-blk-weight-reduced_data")
		}
		for _, tx := range msg.Transactions {
			if err := CheckXBTOutputs(tx); err != nil {
				return err
			}
		}
	}
	return nil
}

// XBTPolicyScriptFlags has the same scheduled-fork semantics as Knots: unified
// signatures are interpreted wherever a fork is scheduled, not only at the tip.
func XBTPolicyScriptFlags(p *chaincfg.Params, height int32, parentTime time.Time) txscript.ScriptFlags {
	flags := txscript.StandardVerifyFlags
	if p.Blake2bHeight > 0 {
		flags |= txscript.ScriptVerifyUnifiedSighash | txscript.ReducedDataMandatoryFlags | txscript.ScriptVerifyNoAnnex
	}
	if p.ReducedDataActive(height, parentTime.Unix()) {
		flags |= txscript.ReducedDataMandatoryFlags | txscript.ScriptVerifyNoAnnex
	}
	return flags
}
