// Copyright (c) 2026 xbtd contributors
// ISC license. Independently implements XBT's opt-in UnifiedSighash.
package txscript

import (
	"bytes"
	"encoding/binary"
	"fmt"
	"github.com/btcsuite/btcd/chainhash/v2"
	"github.com/btcsuite/btcd/wire/v2"
)

const SigHashUnified SigHashType = 0x20
const (
	ScriptVerifyUnifiedSighash      ScriptFlags = 1 << 21
	ScriptVerifyReducedData         ScriptFlags = 1 << 22
	ScriptVerifyNoAnnex             ScriptFlags = 1 << 23
	ScriptVerifyReducedControlBlock ScriptFlags = 1 << 24
	ScriptVerifyBanOpIf             ScriptFlags = 1 << 25
)
const ReducedDataMandatoryFlags = ScriptVerifyReducedData | ScriptVerifyReducedControlBlock | ScriptVerifyBanOpIf | ScriptVerifyDiscourageUpgradeableWitnessProgram | ScriptVerifyDiscourageUpgradeableTaprootVersion | ScriptVerifyDiscourageOpSuccess

// CalcUnifiedSignatureHash commits to every spent output and preserves the script
// type's existing hash-type interpretation. It refuses unavailable prevouts.
// scriptType: 0 legacy/P2SH, 1 SegWit v0, 2 Taproot key path, 3 Tapscript.
func CalcUnifiedSignatureHash(cache *TxSigHashes, hType SigHashType, tx *wire.MsgTx, idx int, fetcher PrevOutputFetcher, scriptCode []byte, scriptType byte, options ...TaprootSigHashOption) ([]byte, error) {
	if tx == nil || idx < 0 || idx >= len(tx.TxIn) || scriptType > 3 || hType > 255 || hType&SigHashUnified == 0 {
		return nil, fmt.Errorf("invalid unified sighash context")
	}
	output := hType & 0x1f
	if scriptType >= 2 && (hType&^(SigHashType(0x1f)|SigHashUnified|SigHashAnyOneCanPay) != 0 || (output != SigHashAll && output != SigHashNone && output != SigHashSingle)) {
		return nil, fmt.Errorf("invalid unified taproot hash type")
	}
	if output == SigHashSingle && idx >= len(tx.TxOut) {
		return nil, fmt.Errorf("unified SINGLE has no corresponding output")
	}
	if fetcher == nil {
		return nil, fmt.Errorf("unified sighash requires all spent outputs")
	}
	if cache == nil || !cache.unifiedReady {
		for _, in := range tx.TxIn {
			if fetcher.FetchPrevOutput(in.PreviousOutPoint) == nil {
				return nil, fmt.Errorf("missing unified prevout")
			}
		}
		cache = NewTxSigHashes(tx, fetcher, true)
	}
	if !cache.unifiedReady {
		return nil, fmt.Errorf("missing unified spent outputs")
	}
	opts := defaultTaprootSighashOptions()
	for _, o := range options {
		o(opts)
	}
	if scriptType == 3 && (len(opts.tapLeafHash) != 32 || opts.extFlag != tapscriptSighashExtFlag) {
		return nil, fmt.Errorf("missing unified tapscript context")
	}
	var m bytes.Buffer
	m.WriteByte(0)
	m.WriteByte(byte(hType))
	_ = binary.Write(&m, binary.LittleEndian, tx.Version)
	_ = binary.Write(&m, binary.LittleEndian, tx.LockTime)
	m.WriteByte(0)
	if hType&SigHashAnyOneCanPay == 0 {
		m.Write(cache.HashPrevOutsV1[:])
		m.Write(cache.HashInputAmountsV1[:])
		m.Write(cache.HashInputScriptsV1[:])
		m.Write(cache.HashSequenceV1[:])
	}
	if output != SigHashNone && output != SigHashSingle {
		m.Write(cache.HashOutputsV1[:])
	}
	m.WriteByte(scriptType)
	input := tx.TxIn[idx]
	if hType&SigHashAnyOneCanPay != 0 {
		_ = wire.WriteOutPoint(&m, 0, 0, &input.PreviousOutPoint)
		_ = wire.WriteTxOut(&m, 0, 0, fetcher.FetchPrevOutput(input.PreviousOutPoint))
		_ = binary.Write(&m, binary.LittleEndian, input.Sequence)
	} else {
		_ = binary.Write(&m, binary.LittleEndian, uint32(idx))
	}
	if scriptType < 2 {
		_ = wire.WriteVarBytes(&m, 0, scriptCode)
	} else {
		if opts.annexHash != nil {
			m.WriteByte(1)
			m.Write(opts.annexHash)
		} else {
			m.WriteByte(0)
		}
	}
	if output == SigHashSingle {
		var b bytes.Buffer
		_ = wire.WriteTxOut(&b, 0, 0, tx.TxOut[idx])
		m.Write(chainhash.HashB(b.Bytes()))
	}
	if scriptType == 3 {
		_ = opts.writeDigestExtensions(&m)
	}
	return chainhash.TaggedHash([]byte("UnifiedSighash"), m.Bytes())[:], nil
}
func (vm *Engine) unifiedECDSA(script []byte, hType SigHashType, witness bool) ([]byte, error) {
	var typ byte
	if witness {
		typ = 1
	}
	return CalcUnifiedSignatureHash(vm.hashCache, hType, &vm.tx, vm.txIdx, vm.prevOutFetcher, script, typ)
}
func (vm *Engine) wantsUnified(hType SigHashType) bool {
	return vm.hasFlag(ScriptVerifyUnifiedSighash) && hType&SigHashUnified != 0
}

// verifyXBTKeySpend keeps chain-selection flags explicit at the VM boundary.
func (vm *Engine) verifyXBTKeySpend(program, rawSig []byte, tx *wire.MsgTx, index int, fetcher PrevOutputFetcher, cache *TxSigHashes, sigCache *SigCache) error {
	verifier, err := newTaprootSigVerifier(program, rawSig, tx, index, fetcher, sigCache, cache, vm.taprootCtx.annex)
	if err != nil {
		return err
	}
	verifier.recordKey = vm.recordVerifiedKey
	verifier.unified = vm.hasFlag(ScriptVerifyUnifiedSighash)
	if !verifier.Verify().sigValid {
		return scriptError(ErrTaprootSigInvalid, "invalid XBT key-path signature")
	}
	return nil
}
