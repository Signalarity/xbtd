package txscript

import (
	"testing"

	"github.com/btcsuite/btcd/wire/v2"
	"github.com/stretchr/testify/require"
)

// TestP2ASpending tests that pay-to-anchor outputs can be spent correctly.
func TestP2ASpending(t *testing.T) {
	tests := []struct {
		name         string
		scriptPubKey []byte
		witness      wire.TxWitness
		sigScript    []byte
		flags        ScriptFlags
		errCode      ErrorCode
	}{
		{
			name: "valid P2A spend with empty witness and " +
				"sigscript",
			scriptPubKey: PayToAnchorScript,
			witness:      wire.TxWitness{},
			sigScript:    []byte{},
			flags:        StandardVerifyFlags,
		},
		{
			name:         "non-empty P2A witness under reduced-data rules",
			scriptPubKey: PayToAnchorScript,
			witness:      wire.TxWitness{[]byte{0x01}},
			flags:        ScriptBip16 | ScriptVerifyWitness | ReducedDataMandatoryFlags,
			errCode:      ErrDiscourageUpgradableWitnessProgram,
		},
		{
			name:         "an empty witness element is still a non-empty stack",
			scriptPubKey: PayToAnchorScript,
			witness:      wire.TxWitness{[]byte{}},
			flags:        StandardVerifyFlags,
			errCode:      ErrDiscourageUpgradableWitnessProgram,
		},
		{
			name:         "non-empty P2A witness under historical consensus rules",
			scriptPubKey: PayToAnchorScript,
			witness:      wire.TxWitness{[]byte{0x01}},
			flags:        ScriptBip16 | ScriptVerifyWitness,
		},
		{
			name:         "P2A with non-empty sigscript should fail",
			scriptPubKey: PayToAnchorScript,
			witness:      wire.TxWitness{},
			sigScript:    []byte{0x01, 0x02},
			flags:        StandardVerifyFlags,
			errCode:      ErrWitnessMalleated,
		},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			// Create a transaction with the P2A output being spent.
			prevTx := wire.NewMsgTx(2)
			prevTx.AddTxOut(&wire.TxOut{
				Value:    1000,
				PkScript: test.scriptPubKey,
			})
			prevTxHash := prevTx.TxHash()

			// Create the spending transaction.
			tx := wire.NewMsgTx(2)
			tx.AddTxIn(&wire.TxIn{
				PreviousOutPoint: wire.OutPoint{
					Hash:  prevTxHash,
					Index: 0,
				},
				SignatureScript: test.sigScript,
				Witness:         test.witness,
			})
			tx.AddTxOut(&wire.TxOut{
				Value:    900,
				PkScript: []byte{OP_TRUE},
			})

			// Create the script engine.
			vm, err := NewEngine(
				test.scriptPubKey, tx, 0,
				test.flags, nil,
				nil, 1000, nil,
			)
			if err == nil {
				err = vm.Execute()
			}
			if test.errCode == 0 {
				require.NoError(t, err)
			} else {
				require.Truef(t, IsErrorCode(err, test.errCode),
					"got %v, want %v", err, test.errCode)
			}
		})
	}
}
