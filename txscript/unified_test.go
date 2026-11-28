package txscript

import (
	"bytes"
	"encoding/hex"
	"encoding/json"
	"github.com/btcsuite/btcd/wire/v2"
	"os"
	"testing"
)

func TestXBTUnifiedVectors(t *testing.T) {
	b, err := os.ReadFile("data/unified_sighash_xbt.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases [][]json.RawMessage
	if err = json.Unmarshal(b, &cases); err != nil {
		t.Fatal(err)
	}
	count := 0
	for n, v := range cases {
		if n == 0 || len(v) < 7 {
			continue
		}
		var script, raw, want string
		var index, hashType, typ int
		_ = json.Unmarshal(v[0], &script)
		_ = json.Unmarshal(v[1], &raw)
		_ = json.Unmarshal(v[2], &index)
		_ = json.Unmarshal(v[3], &hashType)
		_ = json.Unmarshal(v[4], &typ)
		_ = json.Unmarshal(v[6], &want)
		var spent [][]json.RawMessage
		if err = json.Unmarshal(v[5], &spent); err != nil {
			t.Fatal(err)
		}
		tx := wire.NewMsgTx(2)
		data, _ := hex.DecodeString(raw)
		if err = tx.Deserialize(bytes.NewReader(data)); err != nil {
			t.Fatal(err)
		}
		fetch := NewMultiPrevOutFetcher(nil)
		for i, o := range spent {
			var amount int64
			var pk string
			_ = json.Unmarshal(o[0], &amount)
			_ = json.Unmarshal(o[1], &pk)
			p, _ := hex.DecodeString(pk)
			fetch.AddPrevOut(tx.TxIn[i].PreviousOutPoint, &wire.TxOut{Value: amount, PkScript: p})
		}
		code, _ := hex.DecodeString(script)
		var options []TaprootSigHashOption
		if typ == 3 {
			leaf := NewBaseTapLeaf(code).TapHash()
			options = append(options, WithBaseTapscriptVersion(0xffffffff, leaf[:]))
		}
		got, err := CalcUnifiedSignatureHash(nil, SigHashType(hashType), tx, index, fetch, code, byte(typ), options...)
		if err != nil {
			t.Fatalf("vector %d: %v", n, err)
		}
		if hex.EncodeToString(got) != want {
			t.Fatalf("vector %d got %x want %s", n, got, want)
		}
		count++
	}
	if count != 166 {
		t.Fatalf("too few independent vectors: %d", count)
	}
	t.Logf("matched %d independent Knots vectors", count)
}
