package mempool

import (
	"bytes"
	"crypto/sha256"
	"github.com/Signalarity/xbtd/blockchain"
	"github.com/btcsuite/btcd/btcec/v2"
	"github.com/btcsuite/btcd/btcutil/v2"
	"github.com/btcsuite/btcd/txscript/v2"
	"github.com/btcsuite/btcd/wire/v2"
	"testing"
)

func TestKnotsFakeSignatureCreditBypass(t *testing.T) {
	// The reference #470 decoy: 14 skipped checks and 14 signature-shaped
	// witness items dropped before a real 1-of-15 multisig. Static accounting
	// undercharges it, but only one key really verified.
	b := txscript.NewScriptBuilder().AddOp(txscript.OP_1).AddOp(txscript.OP_NOTIF)
	for i := 0; i < 14; i++ {
		b.AddOp(txscript.OP_CHECKSIG)
	}
	b.AddOp(txscript.OP_ENDIF)
	for i := 0; i < 7; i++ {
		b.AddOp(txscript.OP_2DROP)
	}
	b.AddInt64(1)
	key, _ := btcec.PrivKeyFromBytes(bytes.Repeat([]byte{1}, 32))
	for i := 1; i <= 15; i++ {
		k, _ := btcec.PrivKeyFromBytes(bytes.Repeat([]byte{byte(i)}, 32))
		b.AddData(k.PubKey().SerializeCompressed())
	}
	b.AddInt64(15).AddOp(txscript.OP_CHECKMULTISIG)
	script, err := b.Script()
	if err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256(script)
	pk := append([]byte{txscript.OP_0, 32}, sum[:]...)
	funding := wire.NewMsgTx(2)
	funding.AddTxIn(&wire.TxIn{PreviousOutPoint: wire.OutPoint{Index: 1}})
	funding.AddTxOut(&wire.TxOut{Value: 100000, PkScript: pk})
	fund := btcutil.NewTx(funding)
	view := blockchain.NewUtxoViewpoint()
	view.AddTxOuts(fund, 961650)
	spend := wire.NewMsgTx(2)
	spend.AddTxIn(&wire.TxIn{PreviousOutPoint: wire.OutPoint{Hash: *fund.Hash(), Index: 0}})
	spend.AddTxOut(&wire.TxOut{Value: 99000, PkScript: []byte{txscript.OP_TRUE}})
	hashes := txscript.NewTxSigHashes(spend, view)
	sig, err := txscript.RawTxInWitnessSignature(spend, hashes, 0, 100000, script, txscript.SigHashAll, key)
	if err != nil {
		t.Fatal(err)
	}
	witness := wire.TxWitness{nil, sig}
	for i := 0; i < 14; i++ {
		witness = append(witness, bytes.Repeat([]byte{1}, 72))
	}
	spend.TxIn[0].Witness = append(witness, script)
	tx := btcutil.NewTx(spend)
	if err := checkKnotsKeyData(tx, view, nil, PlumbPolicy{}); err != nil {
		t.Fatalf("expected static undercharge in reference bypass: %v", err)
	}
	report := &blockchain.ScriptPolicyReport{}
	flags := txscript.StandardVerifyFlags | txscript.ReducedDataMandatoryFlags | txscript.ScriptVerifyNoAnnex
	if err := blockchain.ValidateTransactionScripts(tx, view, flags, txscript.NewSigCache(100), txscript.NewHashCache(100), report); err != nil {
		t.Fatalf("bypass fixture must be consensus-valid: %v", err)
	}
	if len(report.VerifiedKeys) != 1 || len(report.VerifiedKeys[0]) != 1 {
		t.Fatalf("wrong observed keys: %v", report.VerifiedKeys)
	}
	if err := checkKnotsKeyData(tx, view, report, PlumbPolicy{}); err == nil {
		t.Fatal("fake witness signatures bypassed the post-verification filter")
	}
	if err := checkKnotsKeyData(tx, view, report, PlumbPolicy{PermitFakeMultisig: true}); err != nil {
		t.Fatalf("disabled multisig filter still rejected the transaction: %v", err)
	}
}
