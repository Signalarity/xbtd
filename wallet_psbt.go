// Copyright (c) 2026 xbtd contributors. ISC license.

package main

import (
	"bytes"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"slices"
	"strconv"
	"strings"

	"github.com/Signalarity/xbtd/mempool"
	"github.com/btcsuite/btcd/address/v2"
	"github.com/btcsuite/btcd/btcutil/v2"
	"github.com/btcsuite/btcd/btcutil/v2/hdkeychain"
	"github.com/btcsuite/btcd/chaincfg/v2"
	"github.com/btcsuite/btcd/psbt/v2"
	"github.com/btcsuite/btcd/txscript/v2"
	"github.com/btcsuite/btcd/wire/v2"
)

func (s *rpcServer) walletNextAddress(state *walletState, pending walletState, internal bool) (walletScript, error) {
	used := cloneWalletMap(state.Issued)
	for _, credit := range state.Recovered {
		used[credit.Address] = true
	}
	for _, txs := range []map[string]walletTx{pending.Txs, state.Removed} {
		for _, tx := range txs {
			for _, record := range tx.Records {
				used[record.Address] = true
			}
		}
	}
	for i := range state.Descriptors {
		d := &state.Descriptors[i]
		if d.Internal != internal || !d.Active || !strings.HasPrefix(d.Descriptor, "wpkh(") {
			continue
		}
		first, last, _ := d.indices()
		for index := max(d.Next, first); index <= last; index++ {
			_, _, addresses, err := descriptorScripts(d.Descriptor, index, index, s.cfg.ChainParams)
			if err != nil {
				return walletScript{}, err
			}
			if used[addresses[0]] {
				continue
			}
			d.Next = index + 1
			if state.Issued == nil {
				state.Issued = make(map[string]bool)
			}
			state.Issued[addresses[0]] = true
			return walletScript{addresses[0], d.Descriptor, d.Start, index}, nil
		}
	}
	if internal {
		return walletScript{}, errors.New("import an active change descriptor with unused addresses")
	}
	return walletScript{}, errors.New("import an active receive descriptor with unused addresses")
}

func walletDerivation(desc string, index uint32, params *chaincfg.Params) (*psbt.Bip32Derivation, *psbt.Unknown, error) {
	body, _, _ := strings.Cut(desc, "#")
	key, origin, suffix, err := walletDescriptorKey(body, params)
	if err != nil {
		return nil, nil, err
	}
	if origin == "" {
		if len(suffix) == 1 && suffix[0] <= 1 {
			return nil, psbt.NewXbtdPathHint(suffix[0], index), nil
		}
		return nil, nil, nil
	}
	child, err := key.Derive(index)
	if err != nil {
		return nil, nil, err
	}
	pub, err := child.ECPubKey()
	if err != nil {
		return nil, nil, err
	}
	parts := strings.Split(origin, "/")
	fingerprint, err := hex.DecodeString(parts[0])
	if err != nil || len(fingerprint) != 4 {
		return nil, nil, errors.New("invalid descriptor master fingerprint")
	}
	var path []uint32
	for _, part := range parts[1:] {
		hardened := strings.HasSuffix(part, "'") || strings.HasSuffix(part, "h")
		step, err := strconv.ParseUint(strings.TrimRight(part, "'h"), 10, 31)
		if err != nil {
			return nil, nil, errors.New("invalid descriptor key origin path")
		}
		if hardened {
			step += hdkeychain.HardenedKeyStart
		}
		path = append(path, uint32(step))
	}
	path = append(path, suffix...)
	path = append(path, index)
	return &psbt.Bip32Derivation{PubKey: pub.SerializeCompressed(), MasterKeyFingerprint: binary.LittleEndian.Uint32(fingerprint), Bip32Path: path}, nil, nil
}

func (s *rpcServer) walletPrepare(state *walletState, pending walletState, params []json.RawMessage, useSelection bool) (any, error) {
	var destination string
	var amount, rate int64
	var sendMax bool
	if useSelection && len(params) > 4 && !walletParam(params, 4, &sendMax) {
		return nil, errors.New("the selected-output max flag must be a boolean")
	}
	if !walletParam(params, 0, &destination) || !walletParam(params, 1, &amount) || !walletParam(params, 2, &rate) ||
		amount < 0 || (amount == 0) != sendMax || amount > btcutil.MaxSatoshi || rate < 1 || rate > 1000 {
		return nil, errors.New("supply a destination, positive amount in sats and a fee rate of 1–1000 sats/vB")
	}
	inputs := make(map[string]bool)
	if useSelection {
		var outpoints []string
		if !walletParam(params, 3, &outpoints) || len(outpoints) == 0 || len(outpoints) > 250 {
			return nil, errors.New("select 1–250 wallet outputs")
		}
		for _, key := range outpoints {
			if _, err := wire.NewOutPointFromString(key); err != nil || inputs[key] {
				return nil, errors.New("invalid or duplicate selected outpoint")
			}
			inputs[key] = true
		}
	}
	net := s.cfg.ChainParams
	if !net.Blake2bActive(state.Height) {
		return nil, errors.New("BLAKE2b is not active on this chain")
	}
	addr, err := address.DecodeAddress(destination, net)
	if err != nil || !addr.IsForNet(net) {
		return nil, errors.New("invalid destination on this network")
	}
	paymentScript, err := txscript.PayToAddrScript(addr)
	if err != nil {
		return nil, err
	}
	payment := wire.NewTxOut(amount, paymentScript)
	if !sendMax && mempool.IsDust(payment, cfg.minRelayTxFee) {
		return nil, errors.New("destination amount is below the dust threshold")
	}
	chain := s.cfg.Chain
	tip := chain.TipContext()
	if tip.Height() != state.Height || chain.BestSnapshot().Hash.String() != state.Tip {
		return nil, errors.New("chain changed during wallet query; retry")
	}
	var available []walletCredit
	recoveredFundingUnavailable := false
	for key, credit := range pending.Credits {
		if useSelection && !inputs[key] {
			continue
		}
		if credit.Height < 0 || !strings.HasPrefix(credit.Desc, "wpkh(") {
			continue
		}
		if credit.Coinbase {
			minimum, err := walletCoinbaseMaturity(net, state.Height+1, credit.Height, tip)
			if err != nil || state.Height-credit.Height+1 < minimum {
				continue
			}
		}
		if state.Txs[credit.TxID].Hex == "" {
			recoveredFundingUnavailable = true
			continue
		}
		available = append(available, credit)
	}
	if useSelection && len(available) != len(inputs) {
		return nil, errors.New("a selected output is spent, immature, unconfirmed, or missing its funding transaction; refresh Unspent outputs")
	}
	slices.SortFunc(available, func(a, b walletCredit) int {
		switch {
		case a.Value > b.Value:
			return -1
		case a.Value < b.Value:
			return 1
		case a.TxID != b.TxID:
			return strings.Compare(a.TxID, b.TxID)
		default:
			return int(a.Vout) - int(b.Vout)
		}
	})
	tx := wire.NewMsgTx(2)
	tx.AddTxOut(payment)
	changeScript := make([]byte, 22)
	changeScript[1] = 20
	change := wire.NewTxOut(0, changeScript)
	var total, fee, changeValue int64
	var selected []walletCredit
	funded := false
	for _, credit := range available {
		if len(selected) >= 250 {
			break
		}
		outpoint, err := wire.NewOutPointFromString(credit.TxID + ":" + strconv.FormatUint(uint64(credit.Vout), 10))
		if err != nil {
			return nil, err
		}
		// Estimate upper-bound SegWit v0 signatures, then remove the
		// placeholders before creating the unsigned transaction.
		input := wire.NewTxIn(outpoint, nil, wire.TxWitness{make([]byte, 73), make([]byte, 33)})
		tx.AddTxIn(input)
		selected = append(selected, credit)
		total += credit.Value
		if useSelection && len(selected) != len(inputs) {
			continue
		}
		withoutChange := rate * mempool.GetTxVirtualSize(btcutil.NewTx(tx))
		if sendMax {
			payment.Value = total - withoutChange
			if payment.Value <= 0 || mempool.IsDust(payment, cfg.minRelayTxFee) {
				return nil, errors.New("selected outputs cannot fund a non-dust payment after the fee")
			}
			amount, fee, funded = payment.Value, withoutChange, true
			break
		}
		if total-amount < withoutChange {
			continue
		}
		tx.AddTxOut(change)
		withChange := rate * mempool.GetTxVirtualSize(btcutil.NewTx(tx))
		change.Value = total - amount - withChange
		if change.Value > 0 && !mempool.IsDust(change, cfg.minRelayTxFee) {
			fee, changeValue, funded = withChange, change.Value, true
			break
		}
		tx.TxOut = tx.TxOut[:1]
		// Only add genuine dust residue to the fee. Try more inputs
		// if this selection would discard a spendable change output.
		extra := total - amount - withoutChange
		if extra < mempool.GetDustThreshold(change) {
			fee, funded = total-amount, true
			break
		}
	}
	if !funded {
		if useSelection {
			return nil, errors.New("selected outputs cannot fund this amount and fee without adding another input")
		}
		if recoveredFundingUnavailable {
			return nil, errors.New("the older funding transactions are unavailable on this pruned node; prepare the spend with your signing wallet")
		}
		return nil, errors.New("insufficient eligible confirmed balance for amount and fee")
	}
	var changeDerivation *psbt.Bip32Derivation
	var changePathHint *psbt.Unknown
	var changeAddress string
	if changeValue > 0 {
		next, err := s.walletNextAddress(state, pending, true)
		if err != nil {
			return nil, err
		}
		_, scripts, _, err := descriptorScripts(next.desc, next.index, next.index, net)
		if err != nil {
			return nil, err
		}
		change.PkScript, changeAddress = scripts[0], next.address
		changeDerivation, changePathHint, err = walletDerivation(next.desc, next.index, net)
		if err != nil {
			return nil, err
		}
	}
	for _, input := range tx.TxIn {
		input.Witness = nil
	}
	packet, err := psbt.NewFromUnsignedTx(tx)
	if err != nil {
		return nil, err
	}
	if changeDerivation != nil {
		packet.Outputs[1].Bip32Derivation = []*psbt.Bip32Derivation{changeDerivation}
	}
	if changePathHint != nil {
		packet.Outputs[1].Unknowns = []*psbt.Unknown{changePathHint}
	}
	for i, credit := range selected {
		raw, err := hex.DecodeString(state.Txs[credit.TxID].Hex)
		if err != nil {
			return nil, err
		}
		var previous wire.MsgTx
		if err := previous.Deserialize(bytes.NewReader(raw)); err != nil {
			return nil, err
		}
		if previous.TxHash().String() != credit.TxID || int(credit.Vout) >= len(previous.TxOut) ||
			previous.TxOut[credit.Vout].Value != credit.Value {
			return nil, errors.New("cached funding transaction differs from the wallet output")
		}
		input := &packet.Inputs[i]
		input.NonWitnessUtxo = &previous
		input.WitnessUtxo = previous.TxOut[credit.Vout]
		input.SighashType = txscript.SigHashAll | txscript.SigHashUnified
		derivation, pathHint, err := walletDerivation(credit.Desc, credit.Index, net)
		if err != nil {
			return nil, err
		}
		if derivation != nil {
			input.Bip32Derivation = []*psbt.Bip32Derivation{derivation}
		}
		if pathHint != nil {
			input.Unknowns = []*psbt.Unknown{pathHint}
		}
	}
	encoded, err := packet.B64Encode()
	if err != nil {
		return nil, err
	}
	return map[string]any{"psbt": encoded, "destination": addr.EncodeAddress(), "amount_sats": amount, "fee_sats": fee,
		"change_sats": changeValue, "change_address": changeAddress}, nil
}
