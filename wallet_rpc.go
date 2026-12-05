// Copyright (c) 2026 xbtd contributors. ISC license.

package main

import (
	"bytes"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"reflect"
	"slices"
	"strings"

	"github.com/Signalarity/xbtd/blockchain"
	"github.com/Signalarity/xbtd/btcjson"
	"github.com/Signalarity/xbtd/mempool"
	"github.com/btcsuite/btcd/btcutil/v2"
	"github.com/btcsuite/btcd/chainhash/v2"
	"github.com/btcsuite/btcd/psbt/v2"
	"github.com/btcsuite/btcd/wire/v2"
)

type walletOutput struct {
	TxID             string `json:"txid"`
	Vout             uint32 `json:"vout"`
	Address          string `json:"address"`
	AmountSats       int64  `json:"amount_sats"`
	Coinbase         bool   `json:"coinbase"`
	Confirmations    int32  `json:"confirmations"`
	Status           string `json:"status"`
	Selectable       bool   `json:"selectable"`
	MaturityRequired int32  `json:"maturity_required,omitempty"`
}

func walletError(code int, text string) *btcjson.RPCError {
	return &btcjson.RPCError{Code: btcjson.RPCErrorCode(code), Message: text}
}

func walletParam(params []json.RawMessage, index int, target any) bool {
	return index < len(params) && string(params[index]) != "null" && json.Unmarshal(params[index], target) == nil
}

func walletMethods(method string) bool {
	switch method {
	case "listwallets", "listwalletdir", "createwallet", "xbtd_createwatchwallet", "loadwallet", "unloadwallet", "getwalletinfo",
		"importdescriptors", "listdescriptors", "listsinceblock", "gettransaction",
		"getnewaddress", "xbtd_walletnormalize", "xbtd_walletsummary", "xbtd_walletrecover", "xbtd_walletprepare", "xbtd_walletprepareselected", "xbtd_walletreview", "xbtd_walletbroadcast", "getdeploymentinfo", "estimatesmartfee", "getblockstats", "getrawmempool", "getmempoolentry":
		return true
	default:
		return false
	}
}

func walletRootMethod(method string) bool {
	switch method {
	case "getdeploymentinfo", "estimatesmartfee", "listwallets", "listwalletdir", "createwallet", "xbtd_createwatchwallet", "loadwallet", "unloadwallet":
		return true
	default:
		return false
	}
}

func (s *rpcServer) handleWalletRPC(name string, req *btcjson.Request, quit <-chan struct{}) (any, error) {
	w := s.wallets
	if w == nil {
		return nil, btcjson.ErrRPCMethodNotFound
	}
	if name == shrikeWatchWallet && cfg.ShrikeHistoryCookie != "" {
		if result, err, handled := bridgeShrikeHistory(cfg.ShrikeHistoryCookie, req); handled {
			return result, err
		}
	}
	if req.Method == "getrawmempool" || req.Method == "getmempoolentry" {
		return s.walletMempoolResponse(req.Method, req.Params)
	}
	if req.Method == "xbtd_walletnormalize" {
		var text string
		if !walletParam(req.Params, 0, &text) {
			return nil, walletError(-8, "public descriptor, extended key or address is required")
		}
		descriptors, err := normalizeWalletImport(text, s.cfg.ChainParams)
		if err != nil {
			return nil, walletError(-8, err.Error())
		}
		return descriptors, nil
	}
	if req.Method == "getblockstats" {
		return s.walletBlockStats(req.Params)
	}
	if req.Method == "estimatesmartfee" {
		var blocks uint32
		if !walletParam(req.Params, 0, &blocks) || blocks == 0 {
			return nil, walletError(-8, "confirmation target must be positive")
		}
		if s.cfg.FeeEstimator != nil {
			if fee, err := s.cfg.FeeEstimator.EstimateFee(blocks); err == nil {
				return map[string]any{"feerate": fee, "blocks": blocks}, nil
			}
		}
		return map[string]any{"blocks": blocks, "errors": []string{"Insufficient fee estimation data"}}, nil
	}
	if req.Method == "getdeploymentinfo" {
		result := map[string]any{}
		params := s.cfg.ChainParams
		if params.Blake2bHeight > 0 {
			result["blake2b"] = map[string]any{"height": params.Blake2bHeight, "active": params.Blake2bActive(s.cfg.Chain.BestSnapshot().Height)}
		}
		return result, nil
	}
	if req.Method == "xbtd_createwatchwallet" {
		return s.createWatchWallet(req.Params, quit)
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	params := req.Params
	switch req.Method {
	case "listwallets", "listwalletdir":
		items, err := os.ReadDir(w.dir)
		if err != nil && !errors.Is(err, os.ErrNotExist) {
			return nil, walletError(-4, err.Error())
		}
		names := []string{}
		paths := []map[string]string{}
		for _, item := range items {
			leaf, valid := strings.CutSuffix(item.Name(), ".json")
			if !item.Type().IsRegular() || !valid || !validWalletName(leaf) {
				continue
			}
			paths = append(paths, map[string]string{"name": leaf})
			if loaded, explicit := w.loaded[leaf]; !explicit || loaded {
				names = append(names, leaf)
			}
		}
		if req.Method == "listwalletdir" {
			return map[string]any{"wallets": paths}, nil
		}
		return names, nil
	case "createwallet", "loadwallet", "unloadwallet":
		var requested string
		if !walletParam(params, 0, &requested) || !validWalletName(requested) {
			return nil, walletError(-8, "invalid wallet name")
		}
		_, err := w.read(requested)
		if req.Method == "createwallet" {
			var watch, blank, descriptor, external bool
			var passphrase string
			if !walletParam(params, 1, &watch) || !watch || !walletParam(params, 2, &blank) ||
				!blank || !walletParam(params, 5, &descriptor) || !descriptor ||
				(walletParam(params, 3, &passphrase) && passphrase != "") ||
				(walletParam(params, 7, &external) && external) {
				return nil, walletError(-8, "create a blank descriptor wallet with private keys disabled")
			}
			if err == nil {
				return nil, walletError(-4, "wallet already exists")
			}
			if !errors.Is(err, os.ErrNotExist) {
				return nil, walletError(-4, err.Error())
			}
			if err := w.write(requested, walletState{Descriptors: []walletImport{}}); err != nil {
				return nil, walletError(-4, err.Error())
			}
		} else if errors.Is(err, os.ErrNotExist) {
			return nil, walletError(-18, "wallet not found")
		} else if err != nil {
			return nil, walletError(-4, err.Error())
		}
		w.loaded[requested] = req.Method != "unloadwallet"
		return map[string]any{"name": requested, "warning": ""}, nil
	}

	if !validWalletName(name) {
		return nil, walletError(-19, "select a wallet with /wallet/<name>")
	}
	state, err := w.read(name)
	if loaded, explicit := w.loaded[name]; explicit && !loaded || errors.Is(err, os.ErrNotExist) {
		return nil, walletError(-18, "wallet is not loaded")
	}
	if err != nil {
		return nil, walletError(-4, err.Error())
	}
	switch req.Method {
	case "getwalletinfo":
		return map[string]any{"walletname": name, "scanning": false, "descriptors": true, "private_keys_enabled": false}, nil
	case "listdescriptors":
		var private bool
		if walletParam(params, 0, &private) && private {
			return nil, walletError(-4, "wallet contains public descriptors only")
		}
		descriptors := make([]map[string]any, 0, len(state.Descriptors))
		for _, entry := range state.Descriptors {
			var timestamp int64
			_ = json.Unmarshal(entry.Timestamp, &timestamp)
			result := map[string]any{"desc": entry.Descriptor, "timestamp": timestamp, "active": entry.Active, "internal": entry.Internal}
			if len(entry.Range) != 0 && string(entry.Range) != "null" {
				first, last, _ := entry.indices()
				result["range"] = [2]uint32{first, last}
				result["next"] = entry.Next
			}
			descriptors = append(descriptors, result)
		}
		return map[string]any{"wallet_name": name, "descriptors": descriptors}, nil
	case "importdescriptors":
		var imports []walletImport
		if !walletParam(params, 0, &imports) || len(imports) == 0 || len(imports) > 64 {
			return nil, walletError(-8, "supply between 1 and 64 descriptors")
		}
		results := make([]map[string]any, len(imports))
		for i, entry := range imports {
			results[i] = map[string]any{"success": false}
			entry.Next = 0
			start, err := s.walletStartHeight(entry.Timestamp)
			if err == nil {
				entry.Start = start
				_, _, err = s.walletScripts([]walletImport{entry})
			}
			if err != nil {
				results[i]["error"] = walletError(-8, err.Error())
				continue
			}
			added := slices.Clone(state.Descriptors)
			replace := slices.IndexFunc(added, func(d walletImport) bool { return d.Descriptor == entry.Descriptor })
			if replace >= 0 {
				old := added[replace]
				entry.Start, entry.Next = min(entry.Start, old.Start), old.Next
				oldFirst, oldLast, _ := old.indices()
				first, last, _ := entry.indices()
				if first > oldFirst || last < oldLast {
					results[i]["error"] = walletError(-8, "descriptor range cannot shrink")
					continue
				}
				added[replace] = entry
			} else {
				added = append(added, entry)
			}
			next := state
			next.Descriptors = added
			if len(added) > 64 {
				results[i]["error"] = walletError(-8, "wallet descriptor limit reached")
				continue
			}
			if err := s.scanWallet(&next, true, quit); err != nil {
				results[i]["error"] = walletError(-4, err.Error())
				continue
			}
			if err := w.write(name, next); err != nil {
				return nil, walletError(-4, err.Error())
			}
			state = next
			results[i] = map[string]any{"success": true}
		}
		return results, nil
	}
	oldTip := state.Tip
	if err := s.scanWallet(&state, false, quit); err != nil {
		return nil, walletError(-4, err.Error())
	}
	if state.Tip != oldTip && len(state.Descriptors) != 0 {
		if err := w.write(name, state); err != nil {
			return nil, walletError(-4, err.Error())
		}
	}
	if req.Method == "xbtd_walletrecover" {
		var outpoints []string
		if !walletParam(params, 0, &outpoints) {
			return nil, walletError(-8, "supply outpoints as transaction ID and output-index strings")
		}
		count, err := s.recoverWalletOutputs(&state, outpoints)
		if err != nil {
			return nil, walletError(-4, err.Error())
		}
		if err := w.write(name, state); err != nil {
			return nil, walletError(-4, err.Error())
		}
		return map[string]int{"recovered_outputs": count}, nil
	}
	if err := s.addLiveRecoveredOutputs(&state); err != nil {
		return nil, walletError(-4, err.Error())
	}
	switch req.Method {
	case "getnewaddress", "xbtd_walletprepare", "xbtd_walletprepareselected":
		// Check unconfirmed spends without storing the transient mempool view.
		pending := state
		pending.Credits = cloneWalletMap(state.Credits)
		pending.Txs = cloneWalletMap(state.Txs)
		pending, err = s.walletWithMempool(pending)
		if err != nil {
			return nil, walletError(-4, err.Error())
		}
		var result any
		if req.Method == "getnewaddress" {
			next, err := s.walletNextAddress(&state, pending, false)
			if err != nil {
				return nil, walletError(-4, err.Error())
			}
			result = next.address
		} else {
			result, err = s.walletPrepare(&state, pending, params, req.Method == "xbtd_walletprepareselected")
			if err != nil {
				return nil, walletError(-4, err.Error())
			}
		}
		if err := w.write(name, state); err != nil {
			return nil, walletError(-4, err.Error())
		}
		return result, nil
	case "xbtd_walletreview", "xbtd_walletbroadcast":
		var raw string
		if !walletParam(params, 0, &raw) || raw == "" || len(raw) > 800000 {
			return nil, walletError(-8, "supply a signed PSBT or transaction hex")
		}
		if strings.HasPrefix(raw, "cHNidP") {
			packet, err := psbt.NewFromRawBytes(strings.NewReader(raw), true)
			if err != nil || psbt.MaybeFinalizeAll(packet) != nil {
				return nil, walletError(-8, "PSBT is invalid or missing signatures")
			}
			tx, err := psbt.Extract(packet)
			if err != nil {
				return nil, walletError(-8, "could not extract a signed transaction from the PSBT")
			}
			var buf bytes.Buffer
			if err := tx.Serialize(&buf); err != nil {
				return nil, walletError(-8, "could not serialize the signed transaction")
			}
			raw = hex.EncodeToString(buf.Bytes())
		}
		buf, err := hex.DecodeString(raw)
		if err != nil {
			return nil, walletError(-8, "invalid transaction hex")
		}
		reader := bytes.NewReader(buf)
		var tx wire.MsgTx
		if err := tx.Deserialize(reader); err != nil || reader.Len() != 0 {
			return nil, walletError(-8, "invalid signed transaction")
		}
		if len(tx.TxIn) == 0 {
			return nil, walletError(-8, "transaction has no inputs")
		}
		var valueIn, valueOut int64
		inputs := make(map[wire.OutPoint]bool)
		for _, input := range tx.TxIn {
			if inputs[input.PreviousOutPoint] {
				return nil, walletError(-8, "duplicate transaction input")
			}
			inputs[input.PreviousOutPoint] = true
			credit, ok := state.Credits[input.PreviousOutPoint.String()]
			// The standalone wallet only relays replay-protected P2WPKH spends
			// of its confirmed outputs. The node verifies the actual signatures.
			if !ok || !strings.HasPrefix(credit.Desc, "wpkh(") || len(input.Witness) != 2 ||
				len(input.Witness[0]) < 2 || input.Witness[0][len(input.Witness[0])-1] != 0x21 {
				return nil, walletError(-4, "each input must spend a confirmed wallet output with a replay-protected signature")
			}
			if credit.Value < 0 || credit.Value > btcutil.MaxSatoshi || valueIn > btcutil.MaxSatoshi-credit.Value {
				return nil, walletError(-8, "invalid input value")
			}
			valueIn += credit.Value
		}
		for _, output := range tx.TxOut {
			if output.Value < 0 || output.Value > btcutil.MaxSatoshi || valueOut > btcutil.MaxSatoshi-output.Value {
				return nil, walletError(-8, "invalid output value")
			}
			valueOut += output.Value
		}
		if !s.cfg.ChainParams.Blake2bActive(state.Height) {
			return nil, walletError(-4, "BLAKE2b is not active on this chain")
		}
		fee := valueIn - valueOut
		if fee < 0 {
			return nil, walletError(-8, "transaction outputs exceed its inputs")
		}
		if req.Method == "xbtd_walletreview" {
			decoded, err := handleDecodeRawTransaction(s, btcjson.NewDecodeRawTransactionCmd(raw), quit)
			if err != nil {
				return nil, err
			}
			return map[string]any{"fee_sats": fee, "vsize": mempool.GetTxVirtualSize(btcutil.NewTx(&tx)), "decoded": decoded}, nil
		}
		var approvedFee int64
		if !walletParam(params, 1, &approvedFee) || approvedFee != fee {
			return nil, walletError(-8, "approve the exact fee shown by wallet review")
		}
		return handleSendRawTransaction(s, btcjson.NewSendRawTransactionCmd(raw, nil), quit)
	}

	state, err = s.walletWithMempool(state)
	if err != nil {
		return nil, walletError(-4, err.Error())
	}
	tip := s.cfg.Chain.TipContext()
	if tip.Height() != state.Height || s.cfg.Chain.BestSnapshot().Hash.String() != state.Tip {
		return nil, walletError(-4, "chain changed during wallet query; retry")
	}
	matureNextBlock := func(height int32) bool {
		required, err := walletCoinbaseMaturity(s.cfg.ChainParams, state.Height+1, height, tip)
		return err == nil && state.Height-height+1 >= required
	}
	getRecords := func(txs map[string]walletTx, removed bool) []walletRecord {
		out := []walletRecord{}
		for _, tx := range txs {
			for _, row := range tx.Records {
				switch {
				case removed:
					if _, present := state.Txs[row.TxID]; present {
						continue
					}
					row.Confirmations = -1
				case row.BlockHeight >= 0:
					row.Confirmations = state.Height - row.BlockHeight + 1
					if row.Category == "generate" && !matureNextBlock(row.BlockHeight) {
						row.Category = "immature"
					}
				}
				out = append(out, row)
			}
		}
		slices.SortFunc(out, func(a, b walletRecord) int {
			if a.BlockHeight != b.BlockHeight {
				return int(a.BlockHeight) - int(b.BlockHeight)
			}
			return strings.Compare(a.TxID, b.TxID)
		})
		return out
	}
	switch req.Method {
	case "listsinceblock":
		rows := getRecords(state.Txs, false)
		var since string
		if walletParam(params, 0, &since) && since != "" {
			hash, err := chainhash.NewHashFromStr(since)
			if err != nil {
				return nil, walletError(-8, "invalid block hash")
			}
			// A reorg cursor is outside the main chain. Replay verified
			// retained history and include the removed transactions.
			if height, err := s.cfg.Chain.BlockHeightByHash(hash); err == nil {
				rows = slices.DeleteFunc(rows, func(row walletRecord) bool {
					return row.BlockHeight >= 0 && row.BlockHeight <= height
				})
			}
		}
		removed := []walletRecord{}
		includeRemoved := true
		walletParam(params, 3, &includeRemoved)
		if includeRemoved {
			removed = getRecords(state.Removed, true)
		}
		var target int32
		last := state.Tip
		if walletParam(params, 1, &target) && target > 1 {
			hash, err := s.cfg.Chain.BlockHashByHeight(max(0, state.Height-target+1))
			if err != nil {
				return nil, walletError(-4, err.Error())
			}
			last = hash.String()
		}
		return map[string]any{"transactions": rows, "removed": removed, "lastblock": last}, nil
	case "gettransaction":
		var id string
		if !walletParam(params, 0, &id) {
			return nil, walletError(-8, "transaction ID is required")
		}
		entry, ok := state.Txs[id]
		if !ok {
			return nil, walletError(-5, "transaction is not in this wallet")
		}
		rows := getRecords(map[string]walletTx{id: entry}, false)
		row := rows[0]
		return map[string]any{"hex": entry.Hex, "txid": id, "confirmations": row.Confirmations,
			"blockhash": row.BlockHash, "walletconflicts": []string{}, "details": rows}, nil
	case "xbtd_walletsummary":
		balances := map[string]int64{"confirmed": 0, "pending": 0, "immature": 0}
		outputs := make([]walletOutput, 0, len(state.Credits))
		for _, credit := range state.Credits {
			output := walletOutput{
				TxID: credit.TxID, Vout: credit.Vout, Address: credit.Address,
				AmountSats: credit.Value, Coinbase: credit.Coinbase, Status: "confirmed",
				Confirmations: max(0, state.Height-credit.Height+1),
			}
			if credit.Height < 0 {
				output.Confirmations = 0
				output.Status = "pending"
			} else if credit.Coinbase {
				required, err := walletCoinbaseMaturity(s.cfg.ChainParams, state.Height+1, credit.Height, tip)
				if err == nil {
					output.MaturityRequired = required
				}
				if err != nil || output.Confirmations < required {
					output.Status = "immature"
				}
			}
			output.Selectable = output.Status == "confirmed" && strings.HasPrefix(credit.Desc, "wpkh(") &&
				state.Txs[credit.TxID].Hex != ""
			balances[output.Status] += credit.Value
			outputs = append(outputs, output)
		}
		slices.SortFunc(outputs, func(a, b walletOutput) int {
			if a.Confirmations != b.Confirmations {
				return int(a.Confirmations) - int(b.Confirmations)
			}
			if order := strings.Compare(a.TxID, b.TxID); order != 0 {
				return order
			}
			if a.Vout < b.Vout {
				return -1
			}
			if a.Vout > b.Vout {
				return 1
			}
			return 0
		})
		recovered := 0
		for key := range state.Recovered {
			if _, unspent := state.Credits[key]; unspent {
				recovered++
			}
		}
		start := state.Height
		for _, entry := range state.Descriptors {
			start = min(start, entry.Start)
		}
		result := map[string]any{"height": state.Height, "descriptors": len(state.Descriptors),
			"history_start": start, "recovered_outputs": recovered, "transactions": getRecords(state.Txs, false), "outputs": outputs}
		for kind, value := range balances {
			result[kind] = fmt.Sprintf("%.8f", btcutil.Amount(value).ToBTC())
		}
		return result, nil
	}
	return nil, btcjson.ErrRPCMethodNotFound
}

// createWatchWallet scans both account branches before committing wallet state.
func (s *rpcServer) createWatchWallet(params []json.RawMessage, quit <-chan struct{}) (any, error) {
	var name, key string
	var last uint32
	var restore bool
	if len(params) < 4 || len(params) > 5 || !walletParam(params, 0, &name) ||
		!validWalletName(name) || !walletParam(params, 1, &key) ||
		!walletParam(params, 3, &last) || last > 19999 ||
		(len(params) == 5 && !walletParam(params, 4, &restore)) {
		return nil, walletError(-8, "supply a wallet name, public account, birthday, and last index from 0 to 19999")
	}
	w := s.wallets
	w.mu.Lock()
	original, readErr := w.read(name)
	w.mu.Unlock()
	if readErr == nil && !restore {
		return nil, walletError(-4, "wallet already exists")
	}
	if readErr != nil && !errors.Is(readErr, os.ErrNotExist) {
		return nil, walletError(-4, readErr.Error())
	}

	key = strings.TrimSpace(key)
	chainParams := s.cfg.ChainParams
	if !restore {
		if len(key) > 112 {
			return nil, walletError(-8, "enter one extended public account key")
		}
		var err error
		key, err = normalizeWalletKey(key, chainParams, true)
		if err != nil {
			return nil, walletError(-8, err.Error())
		}
	}
	descriptors, err := normalizeWalletImport(key, chainParams)
	if err != nil {
		return nil, walletError(-8, err.Error())
	}
	if len(descriptors) != 2 || !descriptors[0].Ranged || !descriptors[1].Ranged {
		return nil, walletError(-8, "expected receive and change descriptors for one public account")
	}

	stamp := params[2]
	start, err := s.walletStartHeight(stamp)
	if err != nil {
		return nil, walletError(-8, err.Error())
	}
	bounds := json.RawMessage(fmt.Sprintf("[0,%d]", last))
	state := original
	state.Removed = cloneWalletMap(original.Removed)
	state.Descriptors = make([]walletImport, 0, len(descriptors))
	for _, descriptor := range descriptors {
		entry := walletImport{
			Descriptor: descriptor.Descriptor, Timestamp: stamp, Range: bounds,
			Internal: descriptor.Internal, Active: true, Start: start,
		}
		for _, old := range original.Descriptors {
			if old.Descriptor == entry.Descriptor {
				entry = old
				if start < old.Start {
					entry.Start, entry.Timestamp = start, stamp
				}
				break
			}
		}
		state.Descriptors = append(state.Descriptors, entry)
	}
	for _, old := range original.Descriptors {
		if !slices.ContainsFunc(state.Descriptors, func(entry walletImport) bool {
			return entry.Descriptor == old.Descriptor
		}) {
			return nil, walletError(-8, "existing wallet contains a different descriptor")
		}
	}

	if err := s.scanWallet(&state, true, quit); err != nil {
		return nil, walletError(-4, err.Error())
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	current, err := w.read(name)
	if (readErr == nil && (err != nil || !reflect.DeepEqual(original, current))) ||
		(readErr != nil && !errors.Is(err, os.ErrNotExist)) {
		return nil, walletError(-4, "wallet changed during the scan; retry")
	}
	select {
	case <-quit:
		return nil, walletError(-4, "wallet scan canceled")
	default:
	}
	if err := w.write(name, state); err != nil {
		return nil, walletError(-4, err.Error())
	}
	w.loaded[name] = true
	return map[string]any{"name": name}, nil
}

func cloneWalletMap[K comparable, V any](source map[K]V) map[K]V {
	dest := make(map[K]V, len(source))
	for key, value := range source {
		dest[key] = value
	}
	return dest
}

// walletBlockStats supplies the subset Shrike displays in its block summary.
// Fee percentiles require retained undo data, so omit them when unavailable.
func (s *rpcServer) walletBlockStats(params []json.RawMessage) (any, error) {
	var height int32
	if !walletParam(params, 0, &height) || height < 0 {
		return nil, walletError(-8, "block height must be nonnegative")
	}
	block, err := s.cfg.Chain.BlockByHeight(height)
	if err != nil {
		return nil, walletError(-5, "block data unavailable at this height")
	}
	txs := block.Transactions()
	result := map[string]any{
		"height":       height,
		"blockhash":    block.Hash().String(),
		"txs":          len(txs),
		"time":         block.MsgBlock().Header.Timestamp.Unix(),
		"total_weight": blockchain.GetBlockWeight(block),
	}
	if len(txs) <= 1 {
		return result, nil
	}
	entries, err := s.cfg.Chain.FetchSpendJournal(block)
	if err != nil {
		return result, nil
	}
	type weightedFee struct {
		rate   int64
		weight int64
	}
	fees := make([]weightedFee, 0, len(txs)-1)
	var offset int
	var totalWeight int64
	for _, tx := range txs[1:] {
		msg := tx.MsgTx()
		if len(entries)-offset < len(msg.TxIn) {
			return result, nil
		}
		var fee int64
		for _, entry := range entries[offset : offset+len(msg.TxIn)] {
			fee += entry.Amount
		}
		offset += len(msg.TxIn)
		for _, output := range msg.TxOut {
			fee -= output.Value
		}
		weight := blockchain.GetTransactionWeight(tx)
		totalWeight += weight
		fees = append(fees, weightedFee{rate: fee / mempool.GetTxVirtualSize(tx), weight: weight})
	}
	slices.SortFunc(fees, func(a, b weightedFee) int { return int(a.rate - b.rate) })
	percentiles := make([]int64, 0, 5)
	var weight int64
	var index int
	for _, percentile := range []int64{10, 25, 50, 75, 90} {
		for index < len(fees)-1 && (weight+fees[index].weight)*100 < totalWeight*percentile {
			weight += fees[index].weight
			index++
		}
		percentiles = append(percentiles, fees[index].rate)
	}
	result["feerate_percentiles"] = percentiles
	return result, nil
}
