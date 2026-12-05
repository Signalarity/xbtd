// Copyright (c) 2026 xbtd contributors. ISC license.

// xbtd-wallet-signer derives public BIP84 descriptors and signs XBT P2WPKH
// transactions offline. The GUI passes secrets through a short-lived stdin
// pipe. This helper opens no sockets and persists no keys.
package main

import (
	"bytes"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"

	"github.com/btcsuite/btcd/address/v2"
	"github.com/btcsuite/btcd/btcec/v2"
	"github.com/btcsuite/btcd/btcec/v2/ecdsa"
	"github.com/btcsuite/btcd/btcutil/v2"
	"github.com/btcsuite/btcd/btcutil/v2/hdkeychain"
	"github.com/btcsuite/btcd/chaincfg/v2"
	"github.com/btcsuite/btcd/psbt/v2"
	"github.com/btcsuite/btcd/txscript/v2"
	"github.com/btcsuite/btcd/wire/v2"
)

const unifiedAll = txscript.SigHashAll | txscript.SigHashUnified

type request struct {
	Operation string `json:"operation"`
	Network   string `json:"network"`
	Seed      string `json:"seed"`
	PSBT      string `json:"psbt"`
	Address   string `json:"address"`
	Amount    int64  `json:"amount_sats"`
	Fee       int64  `json:"fee_sats"`
}

type account struct {
	key         *hdkeychain.ExtendedKey
	network     *chaincfg.Params
	fingerprint []byte
	path        [3]uint32
}

func network(name string) (*chaincfg.Params, error) {
	switch name {
	case "mainnet":
		return &chaincfg.MainNetParams, nil
	case "testnet4":
		return &chaincfg.TestNet4Params, nil
	case "regtest":
		return &chaincfg.RegressionNetParams, nil
	default:
		return nil, errors.New("unsupported wallet network")
	}
}

func newAccount(seed []byte, net *chaincfg.Params) (account, error) {
	root, err := hdkeychain.NewMaster(seed, net)
	if err != nil {
		return account{}, err
	}
	defer root.Zero()
	rootPub, err := root.ECPubKey()
	if err != nil {
		return account{}, err
	}
	coin := uint32(1)
	if net.Name == "mainnet" {
		coin = 0
	}
	h := uint32(hdkeychain.HardenedKeyStart)
	path := [3]uint32{h + 84, h + coin, h}
	purpose, err := root.Derive(path[0])
	if err != nil {
		return account{}, err
	}
	defer purpose.Zero()
	coinKey, err := purpose.Derive(path[1])
	if err != nil {
		return account{}, err
	}
	defer coinKey.Zero()
	key, err := coinKey.Derive(path[2])
	if err != nil {
		return account{}, err
	}
	return account{key, net, address.Hash160(rootPub.SerializeCompressed())[:4], path}, nil
}

func (a account) descriptor() (map[string]string, error) {
	public, err := a.key.Neuter()
	if err != nil {
		return nil, err
	}
	xpub := public.String()
	origin := fmt.Sprintf("[%x/84h/%dh/0h]", a.fingerprint, a.path[1]-hdkeychain.HardenedKeyStart)
	return map[string]string{"descriptor": "wpkh(" + origin + xpub + "/<0;1>/*)", "account": xpub}, nil
}

func (a account) keyAt(branchIndex, index uint32) (*btcec.PrivateKey, []byte, error) {
	branch, err := a.key.Derive(branchIndex)
	if err != nil {
		return nil, nil, err
	}
	child, err := branch.Derive(index)
	branch.Zero()
	if err != nil {
		return nil, nil, err
	}
	key, err := child.ECPrivKey()
	child.Zero()
	if err != nil {
		return nil, nil, err
	}
	return key, key.PubKey().SerializeCompressed(), nil
}

func (a account) ownedKey(derivations []*psbt.Bip32Derivation, unknowns []*psbt.Unknown, internalOnly bool) (*btcec.PrivateKey, []byte, error) {
	if len(derivations) == 0 {
		branch, index, ok := psbt.XbtdPathHint(unknowns)
		if ok && branch <= 1 && index < 20000 && (!internalOnly || branch == 1) {
			// The caller checks the derived script against the actual output.
			return a.keyAt(branch, index)
		}
	}
	for _, d := range derivations {
		path := d.Bip32Path
		if len(path) != 5 || d.MasterKeyFingerprint != binary.LittleEndian.Uint32(a.fingerprint) ||
			path[0] != a.path[0] || path[1] != a.path[1] || path[2] != a.path[2] ||
			path[3] > 1 || path[4] >= 20000 || (internalOnly && path[3] != 1) {
			continue
		}
		key, pub, err := a.keyAt(path[3], path[4])
		if err != nil {
			return nil, nil, err
		}
		if !bytes.Equal(pub, d.PubKey) {
			key.Zero()
			continue
		}
		return key, pub, nil
	}
	return nil, nil, errors.New("PSBT key origin does not belong to this wallet")
}

func (a account) payScript(pub []byte) ([]byte, error) {
	witness, err := address.NewAddressWitnessPubKeyHash(address.Hash160(pub), a.network)
	if err != nil {
		return nil, err
	}
	return txscript.PayToAddrScript(witness)
}

func addAmount(total, amount int64) (int64, error) {
	if amount < 0 || amount > btcutil.MaxSatoshi || total > btcutil.MaxSatoshi-amount {
		return 0, errors.New("invalid transaction amount")
	}
	return total + amount, nil
}

func (a account) sign(r request) (map[string]string, error) {
	if r.Amount <= 0 || r.Fee < 0 || len(r.PSBT) == 0 || len(r.PSBT) > 8<<20 {
		return nil, errors.New("invalid spend parameters")
	}
	dest, err := address.DecodeAddress(r.Address, a.network)
	if err != nil || !dest.IsForNet(a.network) {
		return nil, errors.New("invalid payment address")
	}
	expected, err := txscript.PayToAddrScript(dest)
	if err != nil {
		return nil, err
	}
	packet, err := psbt.NewFromRawBytes(strings.NewReader(r.PSBT), true)
	if err != nil {
		return nil, errors.New("invalid unsigned PSBT")
	}
	tx := packet.UnsignedTx
	if len(tx.TxIn) == 0 || len(tx.TxIn) > 250 || len(tx.TxOut) < 1 || len(tx.TxOut) > 2 {
		return nil, errors.New("unexpected transaction inputs or outputs")
	}
	var totalIn, totalOut int64
	paymentFound := false
	for i, out := range tx.TxOut {
		totalOut, err = addAmount(totalOut, out.Value)
		if err != nil {
			return nil, err
		}
		if !paymentFound && out.Value == r.Amount && bytes.Equal(out.PkScript, expected) {
			paymentFound = true
			continue
		}
		key, pub, err := a.ownedKey(packet.Outputs[i].Bip32Derivation, packet.Outputs[i].Unknowns, true)
		if err != nil {
			return nil, errors.New("unexpected transaction output")
		}
		key.Zero()
		change, err := a.payScript(pub)
		if err != nil || !bytes.Equal(change, out.PkScript) {
			return nil, errors.New("invalid wallet change output")
		}
	}
	if !paymentFound {
		return nil, errors.New("payment does not match the approved address and amount")
	}

	prev := txscript.NewMultiPrevOutFetcher(nil)
	keys := make([]*btcec.PrivateKey, len(tx.TxIn))
	pubs := make([][]byte, len(tx.TxIn))
	for i, in := range tx.TxIn {
		p := packet.Inputs[i]
		out := in.PreviousOutPoint
		if prev.FetchPrevOutput(out) != nil || p.SighashType != unifiedAll ||
			p.WitnessUtxo == nil || p.NonWitnessUtxo == nil || p.NonWitnessUtxo.TxHash() != out.Hash ||
			uint64(out.Index) >= uint64(len(p.NonWitnessUtxo.TxOut)) || len(p.PartialSigs) > 0 ||
			len(p.FinalScriptWitness) > 0 || len(p.FinalScriptSig) > 0 {
			return nil, errors.New("input lacks an unsigned replay-protected, fully verified funding transaction")
		}
		actual := p.NonWitnessUtxo.TxOut[out.Index]
		if p.WitnessUtxo.Value != actual.Value || !bytes.Equal(p.WitnessUtxo.PkScript, actual.PkScript) {
			return nil, errors.New("funding output does not match PSBT witness data")
		}
		key, pub, err := a.ownedKey(p.Bip32Derivation, p.Unknowns, false)
		if err != nil {
			return nil, err
		}
		defer key.Zero()
		expectedScript, err := a.payScript(pub)
		if err != nil || !bytes.Equal(expectedScript, actual.PkScript) {
			return nil, errors.New("input is not owned by this wallet")
		}
		totalIn, err = addAmount(totalIn, actual.Value)
		if err != nil {
			return nil, err
		}
		keys[i], pubs[i] = key, pub
		prev.AddPrevOut(out, actual)
	}
	if totalIn-totalOut != r.Fee {
		return nil, errors.New("transaction does not match the approved network fee")
	}
	hashes := txscript.NewTxSigHashes(tx, prev, true)
	for i, in := range tx.TxIn {
		p2pkh, err := address.NewAddressPubKeyHash(address.Hash160(pubs[i]), a.network)
		if err != nil {
			return nil, err
		}
		code, err := txscript.PayToAddrScript(p2pkh)
		if err != nil {
			return nil, err
		}
		digest, err := txscript.CalcUnifiedSignatureHash(hashes, unifiedAll, tx, i, prev, code, 1)
		if err != nil {
			return nil, err
		}
		signature := ecdsa.Sign(keys[i], digest).Serialize()
		in.Witness = wire.TxWitness{append(signature, byte(unifiedAll)), pubs[i]}
	}
	var out bytes.Buffer
	if err := tx.Serialize(&out); err != nil {
		return nil, err
	}
	return map[string]string{"hex": hex.EncodeToString(out.Bytes()), "txid": tx.TxHash().String()}, nil
}

func run() (any, error) {
	decoder := json.NewDecoder(io.LimitReader(os.Stdin, 10<<20))
	var r request
	if err := decoder.Decode(&r); err != nil {
		return nil, errors.New("invalid signing request")
	}
	net, err := network(r.Network)
	if err != nil {
		return nil, err
	}
	seed, err := hex.DecodeString(r.Seed)
	if err != nil || len(seed) != 64 {
		return nil, errors.New("expected a BIP39 seed")
	}
	defer clear(seed)
	a, err := newAccount(seed, net)
	if err != nil {
		return nil, err
	}
	defer a.key.Zero()
	switch r.Operation {
	case "descriptor":
		return a.descriptor()
	case "sign":
		return a.sign(r)
	default:
		return nil, errors.New("unknown wallet operation")
	}
}

func main() {
	result, err := run()
	if err != nil {
		_ = json.NewEncoder(os.Stdout).Encode(map[string]string{"error": err.Error()})
		os.Exit(1)
	}
	_ = json.NewEncoder(os.Stdout).Encode(result)
}
