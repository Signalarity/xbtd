package main

import (
	"encoding/hex"
	"encoding/json"
	"github.com/Signalarity/xbtd/btcjson"
	"github.com/Signalarity/xbtd/mining"
	"github.com/btcsuite/btcd/btcutil/v2"
	"github.com/btcsuite/btcd/wire/v2"
	"testing"
)

func TestLegacyMiningRPCReply(t *testing.T) {
	for _, version := range []btcjson.RPCVersion{"", btcjson.RpcVersion1, btcjson.RpcVersion2} {
		raw, err := createMarshalledReply(version, 17, map[string]int{"height": 126}, nil)
		if err != nil {
			t.Fatal(err)
		}
		var reply struct {
			ID     int `json:"id"`
			Result struct {
				Height int `json:"height"`
			} `json:"result"`
			Error interface{} `json:"error"`
		}
		if err := json.Unmarshal(raw, &reply); err != nil {
			t.Fatal(err)
		}
		if reply.ID != 17 || reply.Result.Height != 126 || reply.Error != nil {
			t.Fatalf("unexpected reply: %s", raw)
		}
	}
	raw, err := createMarshalledReply("", 17, nil, &btcjson.RPCError{Code: -1, Message: "template failed"})
	if err != nil {
		t.Fatal(err)
	}
	var reply btcjson.Response
	if err := json.Unmarshal(raw, &reply); err != nil {
		t.Fatal(err)
	}
	if reply.Error == nil || reply.Error.Message != "template failed" {
		t.Fatalf("error lost: %s", raw)
	}
}

func TestGBTWitnessOutputScript(t *testing.T) {
	block := &wire.MsgBlock{Transactions: []*wire.MsgTx{wire.NewMsgTx(2)}}
	block.Transactions[0].AddTxIn(&wire.TxIn{})
	want := "6a24aa21a9ede2f61c3f71d1defd3fa999dfa36953755c690689799962b48bebd836974e8cf9"
	if got := defaultGBTWitnessCommitment(block); got != want {
		t.Fatalf("coinbase-only commitment %s", got)
	}
	spend := wire.NewMsgTx(2)
	spend.AddTxIn(&wire.TxIn{Witness: wire.TxWitness{[]byte{1, 2, 3}}})
	spend.AddTxOut(&wire.TxOut{Value: 1})
	block.Transactions = append(block.Transactions, spend)
	got := defaultGBTWitnessCommitment(block)
	txs := []*btcutil.Tx{btcutil.NewTx(block.Transactions[0]), btcutil.NewTx(spend)}
	mining.AddWitnessCommitment(txs[0], txs)
	out := block.Transactions[0].TxOut[0].PkScript
	if got != hex.EncodeToString(out) {
		t.Fatalf("witness commitment mismatch %s", got)
	}
}
