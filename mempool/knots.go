// Copyright (c) 2026 xbtd contributors. ISC license.
package mempool

import (
	"github.com/Signalarity/xbtd/blockchain"
	"github.com/btcsuite/btcd/btcutil/v2"
	"github.com/btcsuite/btcd/txscript/v2"
	"github.com/btcsuite/btcd/wire/v2"
)

// checkKnotsKeyData runs both before cryptographic validation (nil report) and
// after it. Exact per-input verified keys are credited only for witness-derived
// scripts, matching Knots #470. It never participates in block acceptance.
func checkKnotsKeyData(tx *btcutil.Tx, view *blockchain.UtxoViewpoint, report *blockchain.ScriptPolicyReport, plumb PlumbPolicy) error {
	total := 0
	for _, out := range tx.MsgTx().TxOut {
		if len(out.PkScript) > 0 && out.PkScript[0] == txscript.OP_RETURN {
			total += len(out.PkScript)
		}
		total += plumbScriptData(out.PkScript, false, plumb.RejectBareEnvelopes)
	}
	if plumb.RejectFakeOutputs {
		total += fakeOutputBytes(tx.MsgTx().TxOut)
	}
	for i, in := range tx.MsgTx().TxIn {
		entry := view.LookupEntry(in.PreviousOutPoint)
		if entry == nil {
			continue
		} // Missing inputs have their own rejection earlier.
		script := entry.PkScript()
		var redeem []byte
		if txscript.IsPayToScriptHash(script) {
			pushes, err := txscript.PushedData(in.SignatureScript)
			if err != nil || len(pushes) == 0 {
				continue
			}
			redeem = pushes[len(pushes)-1]
			script = redeem
		}
		witnessDerived := false
		if txscript.IsPayToWitnessScriptHash(script) && len(in.Witness) > 0 {
			script = in.Witness[len(in.Witness)-1]
			witnessDerived = true
		} else if txscript.IsPayToTaproot(script) {
			witness := in.Witness
			if len(witness) > 0 && len(witness[len(witness)-1]) > 0 && witness[len(witness)-1][0] == txscript.TaprootAnnexTag {
				witness = witness[:len(witness)-1]
			}
			if len(witness) < 2 {
				continue
			}
			script = witness[len(witness)-2]
			witnessDerived = true
		}
		var keys map[string]struct{}
		if witnessDerived && report != nil && len(report.VerifiedKeys) == len(tx.MsgTx().TxIn) {
			keys = report.VerifiedKeys[i]
		}
		if !plumb.PermitFakeMultisig {
			total += txscript.UnprovenPubkeyBytes(script, in.Witness, keys)
		}
		total += plumbScriptData(script, plumb.RejectDeadBranches && witnessDerived, plumb.RejectBareEnvelopes)
	}
	if total > 83 {
		return txRuleError(wire.RejectNonstandard, "txn-datacarrier-exceeded")
	}
	return nil
}

// checkKnotsOutputPolicy applies the default bare-key, bare-multisig, Runes,
// bare-datacarrier and CAT21 rules. Other specialized Knots filters are tracked
// separately in the compatibility matrix; this is not a claim of full parity.
func checkKnotsOutputPolicy(tx *btcutil.Tx, rejectTokenMessages bool) error {
	if tx.MsgTx().LockTime == 21 {
		return txRuleError(wire.RejectNonstandard, "parasite-cat21")
	}
	monetary, data := 0, 0
	for _, out := range tx.MsgTx().TxOut {
		switch txscript.GetScriptClass(out.PkScript) {
		case txscript.PubKeyTy:
			return txRuleError(wire.RejectNonstandard, "bare-pubkey")
		case txscript.MultiSigTy:
			return txRuleError(wire.RejectNonstandard, "bare-multisig")
		case txscript.NullDataTy:
			data++
			if len(out.PkScript) > 2 && out.PkScript[1] == txscript.OP_13 {
				return txRuleError(wire.RejectNonstandard, "tokens-runes")
			}
			if rejectTokenMessages {
				if reason := tokenMessageReason(out.PkScript); reason != "" {
					return txRuleError(wire.RejectNonstandard, reason)
				}
			}
		default:
			if !IsDust(out, 1000) {
				monetary++
			}
		}
	}
	if monetary == 0 && data > 0 {
		return txRuleError(wire.RejectNonstandard, "bare-datacarrier")
	}
	return nil
}
