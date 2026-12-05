package blockchain

import (
	"crypto/sha256"
	"github.com/btcsuite/btcd/btcutil/v2"
	"github.com/btcsuite/btcd/chaincfg/v2"
	"github.com/btcsuite/btcd/txscript/v2"
	"github.com/btcsuite/btcd/wire/v2"
	"testing"
)

// Compact immutable ancestry lets maturity boundaries use the actual mainnet
// heights without manufacturing a million unrelated blocks.
type maturityContext struct {
	height       int32
	expiry       int64
	expiryOrigin int32
}

func (n maturityContext) Height() int32 { return n.height }
func (n maturityContext) Bits() uint32  { return 0 }
func (n maturityContext) Timestamp() int64 {
	if n.height >= n.expiryOrigin-1 {
		return n.expiry
	}
	return n.expiry - 1
}
func (n maturityContext) Parent() HeaderCtx {
	if n.height == 0 {
		return nil
	}
	n.height--
	return n
}

func TestP2AWitnessReducedData(t *testing.T) {
	forkHeight := chaincfg.MainNetParams.Blake2bHeight
	tests := []struct {
		name         string
		outputHeight int32
		witness      wire.TxWitness
		wantError    bool
	}{
		{"empty witness after activation", forkHeight, nil, false},
		{"non-empty witness after activation", forkHeight, wire.TxWitness{[]byte{1}}, true},
		{"non-empty witness on grandfathered output", forkHeight - 1, wire.TxWitness{[]byte{1}}, false},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			outpoint := wire.OutPoint{Index: 1}
			view := NewUtxoViewpoint()
			view.entries[outpoint] = &UtxoEntry{
				amount: 10000, pkScript: txscript.PayToAnchorScript, blockHeight: test.outputHeight,
			}
			msg := wire.NewMsgTx(2)
			input := &wire.TxIn{PreviousOutPoint: outpoint, Witness: test.witness}
			msg.AddTxIn(input)
			msg.AddTxOut(&wire.TxOut{Value: 9000, PkScript: []byte{txscript.OP_TRUE}})
			flags := txscript.ScriptBip16 | txscript.ScriptVerifyWitness | txscript.ReducedDataMandatoryFlags
			validator := newTxValidator(view, flags, nil, txscript.NewHashCache(10))
			validator.reducedStart = forkHeight
			err := validator.Validate([]*txValidateItem{{
				txInIndex: 0, txIn: input, tx: btcutil.NewTx(msg), sigHashes: txscript.NewTxSigHashes(msg, view),
			}})
			if test.wantError {
				if rule, ok := err.(RuleError); !ok || rule.ErrorCode != ErrScriptValidation {
					t.Fatalf("expected script validation failure, got %v", err)
				}
			} else if err != nil {
				t.Fatalf("expected valid spend, got %v", err)
			}
		})
	}
}
func (n maturityContext) RelativeAncestorCtx(d int32) HeaderCtx {
	if d < 0 || d > n.height {
		return nil
	}
	n.height -= d
	return n
}

func TestXBTMainnetMaturity(t *testing.T) {
	p := &chaincfg.MainNetParams
	tests := []struct {
		name                              string
		spend, origin, expiryOrigin, want int32
	}{
		{"before historical", 973439, 973338, 2000000, 100},
		{"historical first", 973440, 973440, 2000000, 6480},
		{"old coin exempt", 979919, 973439, 2000000, 100},
		{"historical last", 979919, 973440, 2000000, 6480},
		{"historical release", 979920, 973440, 2000000, 100},
		{"new long first", 979919, 979919, 2000000, 25920},
		{"long persists after expiry", 1100000, 979919, 1000000, 25920},
		{"new coin at expiry", 1100000, 1000005, 1000000, 100},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			parent := maturityContext{tt.spend - 1, p.RdtsExpiryTime, tt.expiryOrigin}
			got, err := RequiredCoinbaseMaturity(p, tt.spend, tt.origin, parent)
			if err != nil || got != tt.want {
				t.Fatalf("got %d, %v; want %d", got, err, tt.want)
			}
		})
	}
	if _, err := RequiredCoinbaseMaturity(p, 1000000, 979919, nil); err == nil {
		t.Fatal("missing ancestry must fail closed")
	}
	wrong := maturityContext{1, p.RdtsExpiryTime, 2000000}
	if _, err := RequiredCoinbaseMaturity(p, 1000000, 979919, wrong); err == nil {
		t.Fatal("wrong chain height must fail closed")
	}
}
func TestXBTOutputBoundaries(t *testing.T) {
	for _, tt := range []struct {
		n     int
		op    byte
		valid bool
	}{{0, 0, true}, {34, 0, true}, {35, 0, false}, {83, txscript.OP_RETURN, true}, {84, txscript.OP_RETURN, false}} {
		script := make([]byte, tt.n)
		if tt.n > 0 {
			script[0] = tt.op
		}
		tx := wire.NewMsgTx(2)
		tx.AddTxOut(&wire.TxOut{PkScript: script})
		if (CheckXBTOutputs(tx) == nil) != tt.valid {
			t.Fatalf("script length %d opcode %x", tt.n, tt.op)
		}
	}
}
func TestXBTHeaderActivation(t *testing.T) {
	p := chaincfg.MainNetParams
	for _, height := range []int32{p.Blake2bHeight - 1, p.Blake2bHeight, p.Blake2bHeight + 1} {
		parent := maturityContext{height - 1, p.RdtsExpiryTime, 2000000}
		h := wire.BlockHeader{HeaderV2: height >= p.Blake2bHeight}
		if h.HeaderV2 {
			h.XBT.Height = height
		}
		if err := checkXBTHeader(&h, parent, &p); err != nil {
			t.Fatal(err)
		}
		h.HeaderV2 = !h.HeaderV2
		if err := checkXBTHeader(&h, parent, &p); err == nil {
			t.Fatal("accepted wrong proof-of-work format")
		}
	}
	if !p.ReducedDataActive(p.Blake2bHeight, p.RdtsExpiryTime-1) || p.ReducedDataActive(p.Blake2bHeight, p.RdtsExpiryTime) {
		t.Fatal("RDTS expiry boundary")
	}
}

func TestXBTSixMonthSpendEnforcement(t *testing.T) {
	p := &chaincfg.MainNetParams
	const origin int32 = 979919
	op := wire.OutPoint{Index: 1}
	view := NewUtxoViewpoint()
	view.entries[op] = &UtxoEntry{amount: 10000, pkScript: []byte{txscript.OP_TRUE}, blockHeight: origin, packedFlags: tfCoinBase}
	msg := wire.NewMsgTx(2)
	msg.AddTxIn(&wire.TxIn{PreviousOutPoint: op})
	msg.AddTxOut(&wire.TxOut{Value: 9000, PkScript: []byte{txscript.OP_TRUE}})
	tx := btcutil.NewTx(msg)
	for _, depth := range []int32{99, 100, 25919, 25920, 25921} {
		spend := origin + depth
		parent := maturityContext{spend - 1, p.RdtsExpiryTime, 2000000}
		fee, err := CheckTransactionInputs(tx, spend, view, p, parent)
		if depth < 25920 && err == nil {
			t.Fatalf("accepted immature coinbase at depth %d", depth)
		}
		if depth >= 25920 && (err != nil || fee != 1000) {
			t.Fatalf("rejected mature coinbase at depth %d: %v, fee %d", depth, err, fee)
		}
	}
}

// The latest Knots split deliberately grandfathers reduced element limits but
// never grandfathers the annex ban. Exercise the real per-input VM flag path.
func TestXBTGrandfatheredInput(t *testing.T) {
	p := &chaincfg.MainNetParams
	script := []byte{txscript.OP_DROP, txscript.OP_TRUE}
	sum := sha256.Sum256(script)
	pk := append([]byte{txscript.OP_0, 32}, sum[:]...)
	op := wire.OutPoint{Index: 1}
	for _, old := range []bool{true, false} {
		view := NewUtxoViewpoint()
		height := p.Blake2bHeight
		if old {
			height--
		}
		view.entries[op] = &UtxoEntry{amount: 10000, pkScript: pk, blockHeight: height}
		msg := wire.NewMsgTx(2)
		msg.AddTxIn(&wire.TxIn{PreviousOutPoint: op, Witness: wire.TxWitness{make([]byte, 257), script}})
		msg.AddTxOut(&wire.TxOut{Value: 9000, PkScript: []byte{txscript.OP_TRUE}})
		tx := btcutil.NewTx(msg)
		flags := txscript.ScriptBip16 | txscript.ScriptVerifyWitness | txscript.ReducedDataMandatoryFlags | txscript.ScriptVerifyNoAnnex
		v := newTxValidator(view, flags, nil, txscript.NewHashCache(10))
		v.reducedStart = p.Blake2bHeight
		err := v.Validate([]*txValidateItem{{txInIndex: 0, txIn: msg.TxIn[0], tx: tx, sigHashes: txscript.NewTxSigHashes(msg, view)}})
		if old && err != nil {
			t.Fatalf("old output was not grandfathered: %v", err)
		}
		if !old && err == nil {
			t.Fatal("new output bypassed reduced element size")
		}
	}
}
