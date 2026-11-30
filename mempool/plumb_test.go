// Copyright (c) 2026 xbtd contributors. ISC license.

package mempool

import (
	"bytes"
	"testing"

	"github.com/btcsuite/btcd/txscript/v2"
	"github.com/btcsuite/btcd/wire/v2"
)

func TestPlumbDataFilters(t *testing.T) {
	push := append([]byte{20}, bytes.Repeat([]byte{'a'}, 20)...)
	envelope := append(append([]byte{}, push...), txscript.OP_DROP)
	dead := append([]byte{txscript.OP_1, txscript.OP_NOTIF}, push...)
	dead = append(dead, txscript.OP_ENDIF)
	if plumbScriptData(envelope, false, true) != len(envelope) || plumbScriptData(envelope, true, false) != 0 {
		t.Fatal("bare-envelope option did not independently control push/drop accounting")
	}
	if plumbScriptData(dead, true, false) != len(dead) || plumbScriptData(dead, false, true) != 0 {
		t.Fatal("dead-branch option did not independently control branch accounting")
	}
	pkScript := append([]byte{txscript.OP_0, 20}, bytes.Repeat([]byte{'a'}, 20)...)
	if got := fakeOutputBytes([]*wire.TxOut{{PkScript: pkScript}}); got != 29 {
		t.Fatalf("fake output counted %d bytes, want 29", got)
	}
}

func TestPlumbTokenMessages(t *testing.T) {
	for _, tc := range []struct {
		chunks [][]byte
		reason string
	}{
		{[][]byte{[]byte(`{"p":"brc-20","op":"mint"}`)}, "tokens-json"},
		{[][]byte{[]byte(`{"\u0070":`), []byte(`"brc-20"}`)}, "tokens-json"},
		{[][]byte{[]byte("omni"), {0, 0, 0, 1}}, "tokens-omni"},
		{[][]byte{[]byte(`{"nested":{"p":"brc-20"}}`)}, ""},
		{[][]byte{[]byte("omnibus")}, ""},
	} {
		builder := txscript.NewScriptBuilder().AddOp(txscript.OP_RETURN)
		for _, chunk := range tc.chunks {
			builder.AddData(chunk)
		}
		script, err := builder.Script()
		if err != nil {
			t.Fatal(err)
		}
		if reason := tokenMessageReason(script); reason != tc.reason {
			t.Fatalf("token filter returned %q for %q, want %q", reason, tc.chunks, tc.reason)
		}
	}
}
