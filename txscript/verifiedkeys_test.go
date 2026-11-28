package txscript

import (
	"bytes"
	"github.com/btcsuite/btcd/btcec/v2"
	"github.com/btcsuite/btcd/wire/v2"
	"testing"
)

func TestVerifiedKeyCredit(t *testing.T) {
	key, _ := btcec.PrivKeyFromBytes(bytes.Repeat([]byte{1}, 32))
	pub := key.PubKey().SerializeCompressed()
	script, _ := NewScriptBuilder().AddData(pub).AddOp(OP_CHECKSIG).Script()
	tx := wire.NewMsgTx(2)
	tx.AddTxIn(&wire.TxIn{PreviousOutPoint: wire.OutPoint{Index: 1}, Sequence: 0xffffffff})
	tx.AddTxOut(&wire.TxOut{Value: 1, PkScript: []byte{OP_TRUE}})
	sig, err := RawTxInSignature(tx, 0, script, SigHashAll, key)
	if err != nil {
		t.Fatal(err)
	}
	tx.TxIn[0].SignatureScript, _ = NewScriptBuilder().AddData(sig).Script()
	cache := NewSigCache(100)
	for _, cached := range []bool{false, true} {
		vm, err := NewEngine(script, tx, 0, 0, cache, nil, 2, nil)
		if err != nil {
			t.Fatal(err)
		}
		vm.EnableKeyRecording()
		if err := vm.Execute(); err != nil {
			t.Fatal(err)
		}
		keys := vm.VerifiedKeys()
		if _, ok := keys[string(pub)]; !ok || len(keys) != 1 {
			t.Fatalf("cached=%v: missing exact verified key", cached)
		}
		if _, ok := keys[string(key.PubKey().SerializeUncompressed())]; ok {
			t.Fatal("different serialization borrowed key credit")
		}
		delete(keys, string(pub))
		if len(vm.VerifiedKeys()) != 1 {
			t.Fatal("record exposed mutable engine map")
		}
	}
	// A failed CHECKSIG followed by NOT succeeds as a script, but gives no key credit.
	failing := append(append([]byte{}, script...), OP_NOT)
	vm, err := NewEngine(failing, tx, 0, 0, cache, nil, 2, nil)
	if err != nil {
		t.Fatal(err)
	}
	vm.EnableKeyRecording()
	if err := vm.Execute(); err != nil {
		t.Fatal(err)
	}
	if len(vm.VerifiedKeys()) != 0 {
		t.Fatal("failed signature was credited")
	}
	// An empty signature is also no proof even when the overall script succeeds.
	tx.TxIn[0].SignatureScript = []byte{OP_0}
	vm, err = NewEngine(failing, tx, 0, 0, cache, nil, 2, nil)
	if err != nil {
		t.Fatal(err)
	}
	vm.EnableKeyRecording()
	if err := vm.Execute(); err != nil {
		t.Fatal(err)
	}
	if len(vm.VerifiedKeys()) != 0 {
		t.Fatal("empty signature was credited")
	}
}
