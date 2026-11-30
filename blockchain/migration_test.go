package blockchain

import (
	"bytes"
	"encoding/binary"
	"strings"
	"testing"

	"github.com/btcsuite/btcd/btcutil/v2"
	"github.com/btcsuite/btcd/chaincfg/v2"
	"github.com/btcsuite/btcd/chainhash/v2"
	"github.com/btcsuite/btcd/txscript/v2"
	"github.com/btcsuite/btcd/wire/v2"
)

func snapshotFixture(t *testing.T, groups [][]uint32) []byte {
	t.Helper()
	var b bytes.Buffer
	b.Write([]byte{'u', 't', 'x', 'o', 255})
	binary.Write(&b, binary.LittleEndian, uint16(2))
	binary.Write(&b, binary.LittleEndian, uint32(chaincfg.RegressionNetParams.Net))
	var base chainhash.Hash
	base[0] = 99
	b.Write(base[:])
	var count uint64
	for _, g := range groups {
		count += uint64(len(g))
	}
	binary.Write(&b, binary.LittleEndian, count)
	entry := &UtxoEntry{amount: 1234, blockHeight: 1, pkScript: []byte{txscript.OP_TRUE}, packedFlags: tfCoinBase}
	raw, err := serializeUtxoEntry(entry)
	if err != nil {
		t.Fatal(err)
	}
	for _, g := range groups {
		var txid chainhash.Hash
		txid[0] = 1
		b.Write(txid[:])
		wire.WriteVarInt(&b, 0, uint64(len(g)))
		for _, index := range g {
			wire.WriteVarInt(&b, 0, uint64(index))
			b.Write(raw)
		}
	}
	return b.Bytes()
}
func TestMigrationStreamAndStoredCommitment(t *testing.T) {
	chain, cleanup, err := chainSetup("migration-stream", &chaincfg.RegressionNetParams)
	if err != nil {
		t.Fatal(err)
	}
	defer cleanup()
	chain.pruneTarget = 1536 * 1024 * 1024
	// Source cursor order can differ from numeric output order at VLQ boundaries.
	input := snapshotFixture(t, [][]uint32{{16512, 127, 16511}})
	info, err := chain.ImportKnotsUTXOStream(bytes.NewReader(input), nil)
	if err != nil {
		t.Fatal(err)
	}
	if info.Complete || info.Coins != 3 || info.TotalSatoshi != 3702 {
		t.Fatalf("wrong staged metadata: %+v", info)
	}
	digest, count, err := chain.MigrationUTXOCommitment()
	if err != nil || digest != info.UTXOHash || count != 3 {
		t.Fatalf("database commitment differs: %s %d %v", digest, count, err)
	}
	_, err = New(&Config{DB: chain.db, ChainParams: &chaincfg.RegressionNetParams, TimeSource: NewMedianTime(), Prune: 1536 * 1024 * 1024})
	if err == nil || !strings.Contains(err.Error(), "incomplete") {
		t.Fatalf("normal node accepted incomplete state: %v", err)
	}
}
func TestMigrationRejectsMalformedSnapshots(t *testing.T) {
	valid := snapshotFixture(t, [][]uint32{{0}})
	wrongNetwork := append([]byte{}, valid...)
	wrongNetwork[7] ^= 1
	overflow := append([]byte{}, valid[:51+32+1+1]...)
	overflow = append(overflow, bytes.Repeat([]byte{255}, 12)...)
	cases := map[string][]byte{
		"truncated header": valid[:5], "wrong network": wrongNetwork,
		"truncated coin": valid[:len(valid)-1], "trailing payload": append(append([]byte{}, valid...), 1),
		"duplicate output":            snapshotFixture(t, [][]uint32{{0, 0}}),
		"duplicate transaction group": snapshotFixture(t, [][]uint32{{0}, {1}}),
		"overflowing varint":          overflow,
	}
	for name, input := range cases {
		t.Run(name, func(t *testing.T) {
			chain, cleanup, err := chainSetup("migration-malformed", &chaincfg.RegressionNetParams)
			if err != nil {
				t.Fatal(err)
			}
			defer cleanup()
			chain.pruneTarget = 1536 * 1024 * 1024
			if _, err := chain.ImportKnotsUTXOStream(bytes.NewReader(input), nil); err == nil {
				t.Fatal("accepted malformed snapshot")
			}
			info, err := ReadMigrationInfo(chain.db)
			if err != nil || info == nil || info.Complete {
				t.Fatalf("failed import became loadable: %v %+v", err, info)
			}
		})
	}
}

func TestMigrationPreservesKnotsUTXOInclusion(t *testing.T) {
	// Core encodes any 33-byte 02/03 P2PK key compactly, even a key that is
	// not a curve point. btcd stores that script in its general encoding.
	raw := append([]byte{3, 0, 2}, bytes.Repeat([]byte{255}, 32)...)
	entry, err := readSnapshotCoin(bytes.NewReader(raw))
	if err != nil {
		t.Fatal(err)
	}
	if len(entry.PkScript()) != 35 || entry.PkScript()[1] != 2 {
		t.Fatal("invalid-point P2PK script was not preserved")
	}
	converted, err := serializeUtxoEntry(entry)
	if err != nil {
		t.Fatal(err)
	}
	restored, err := deserializeUtxoEntry(converted)
	if err != nil || !bytes.Equal(restored.PkScript(), entry.PkScript()) {
		t.Fatal("script changed during destination conversion")
	}
	malformed := []byte{txscript.OP_PUSHDATA1}
	if isProvablyUnspendableUTXO(malformed) {
		t.Fatal("Knots retains malformed scripts in its UTXO commitment")
	}
	var tx wire.MsgTx
	tx.AddTxIn(&wire.TxIn{PreviousOutPoint: wire.OutPoint{Index: 1}})
	tx.AddTxOut(&wire.TxOut{Value: 0, PkScript: malformed})
	view := NewUtxoViewpoint()
	wrapped := btcutil.NewTx(&tx)
	view.AddTxOuts(wrapped, 1)
	if view.LookupEntry(wire.OutPoint{Hash: *wrapped.Hash(), Index: 0}) == nil {
		t.Fatal("new malformed output was dropped from UTXO set")
	}
}
