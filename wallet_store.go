// Copyright (c) 2026 xbtd contributors. ISC license.

package main

import (
	"bytes"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"

	"github.com/Signalarity/xbtd/blockchain"
	"github.com/Signalarity/xbtd/database"
	"github.com/btcsuite/btcd/btcutil/v2"
	"github.com/btcsuite/btcd/chainhash/v2"
	"github.com/btcsuite/btcd/wire/v2"
)

type walletImport struct {
	Descriptor string          `json:"desc"`
	Timestamp  json.RawMessage `json:"timestamp"`
	Range      json.RawMessage `json:"range,omitempty"`
	Internal   bool            `json:"internal"`
	Active     bool            `json:"active"`
	Start      int32           `json:"start"`
	Next       uint32          `json:"next"`
}

func (d walletImport) indices() (uint32, uint32, error) {
	if len(d.Range) == 0 || string(d.Range) == "null" {
		return 0, 0, nil
	}
	var end uint32
	if json.Unmarshal(d.Range, &end) == nil {
		return 0, end, nil
	}
	var pair []uint32
	if json.Unmarshal(d.Range, &pair) != nil || len(pair) != 2 || pair[0] > pair[1] {
		return 0, 0, errors.New("invalid descriptor range")
	}
	return pair[0], pair[1], nil
}

type walletRecord struct {
	Address       string   `json:"address,omitempty"`
	Parents       []string `json:"parent_descs,omitempty"`
	Category      string   `json:"category"`
	Amount        float64  `json:"amount"`
	Vout          uint32   `json:"vout"`
	Confirmations int32    `json:"confirmations"`
	BlockHash     string   `json:"blockhash,omitempty"`
	BlockIndex    int      `json:"blockindex"`
	BlockTime     int64    `json:"blocktime"`
	BlockHeight   int32    `json:"blockheight"`
	TxID          string   `json:"txid"`
	Time          int64    `json:"time"`
	TimeReceived  int64    `json:"timereceived"`
	Conflicts     []string `json:"walletconflicts"`
}

type walletCredit struct {
	Address  string
	Desc     string
	TxID     string
	Vout     uint32
	Value    int64
	Height   int32
	Coinbase bool
	Index    uint32
}

type walletTx struct {
	Hex     string
	Records []walletRecord
}

type walletState struct {
	Descriptors []walletImport
	Height      int32
	Tip         string
	Credits     map[string]walletCredit
	Txs         map[string]walletTx
	Removed     map[string]walletTx
	Issued      map[string]bool
	Recovered   map[string]walletCredit
}

type walletStore struct {
	mu     sync.Mutex
	dir    string
	loaded map[string]bool
}

func newWalletStore(dir string) *walletStore {
	return &walletStore{dir: filepath.Join(dir, "descriptor-wallets"), loaded: make(map[string]bool)}
}

func validWalletName(name string) bool {
	if name == "" || len(name) > 64 || name == "." || name == ".." {
		return false
	}
	for _, ch := range name {
		if !strings.ContainsRune("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-", ch) {
			return false
		}
	}
	return true
}

func (w *walletStore) path(name string) string {
	return filepath.Join(w.dir, name+".json")
}

func (w *walletStore) read(name string) (walletState, error) {
	var state walletState
	data, err := os.ReadFile(w.path(name))
	if err != nil {
		return state, err
	}
	if err := json.Unmarshal(data, &state); err != nil {
		return state, err
	}
	return state, nil
}

func (w *walletStore) write(name string, state walletState) error {
	if err := os.MkdirAll(w.dir, 0700); err != nil {
		return err
	}
	f, err := os.CreateTemp(w.dir, ".wallet-")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	defer f.Close()
	if err := json.NewEncoder(f).Encode(state); err != nil {
		return err
	}
	if err := f.Sync(); err != nil {
		return err
	}
	if err := f.Close(); err != nil {
		return err
	}
	return os.Rename(f.Name(), w.path(name))
}

func (s *rpcServer) oldestWalletBlock(chain *blockchain.BlockChain, height int32) (int32, error) {
	if cfg.Prune == 0 {
		return 0, nil
	}
	for low, high := int32(0), height; low <= high; {
		mid := low + (high-low)/2
		hash, err := chain.BlockHashByHeight(mid)
		if err != nil {
			return 0, err
		}
		var present bool
		err = s.cfg.DB.View(func(tx database.Tx) error {
			var err error
			present, err = tx.HasBlock(hash)
			return err
		})
		if err != nil {
			return 0, err
		}
		if present {
			if mid == low {
				return mid, nil
			}
			high = mid
		} else {
			low = mid + 1
		}
	}
	return 0, errors.New("no retained chain blocks are available")
}

func (s *rpcServer) walletStartHeight(stamp json.RawMessage) (int32, error) {
	chain := s.cfg.Chain
	height := chain.BestSnapshot().Height
	if string(stamp) == `"now"` {
		return height, nil
	}
	var seconds int64
	if json.Unmarshal(stamp, &seconds) != nil || seconds < 0 || string(stamp) == "null" {
		return 0, errors.New("timestamp must be an epoch second or now")
	}
	oldest, err := s.oldestWalletBlock(chain, height)
	if err != nil {
		return 0, err
	}
	// Reject birthdays outside retained history instead of reporting a partial wallet.
	if oldest != 0 {
		hash, err := chain.BlockHashByHeight(oldest)
		if err != nil {
			return 0, err
		}
		header, err := chain.HeaderByHash(hash)
		if err != nil {
			return 0, err
		}
		if seconds < header.Timestamp.Unix()+7200 {
			return 0, errors.New("wallet birthday is before the safe rescan range of this pruned node")
		}
	}
	// Median time is monotonic even when individual block timestamps are
	// out of order. Include a two-hour margin for the supplied birthday.
	return max(oldest, chain.HeightForMedianTime(seconds-7200)), nil
}

func (s *rpcServer) walletScripts(imports []walletImport) (map[string][]walletScript, int32, error) {
	scripts := make(map[string][]walletScript)
	start := s.cfg.Chain.BestSnapshot().Height
	for _, d := range imports {
		first, last, err := d.indices()
		if err != nil {
			return nil, 0, err
		}
		desc, keys, addrs, err := descriptorScripts(d.Descriptor, first, last, s.cfg.ChainParams)
		if err != nil {
			return nil, 0, err
		}
		start = min(start, d.Start)
		for i, key := range keys {
			scripts[string(key)] = append(scripts[string(key)], walletScript{addrs[i], desc, d.Start, first + uint32(i)})
		}
		if len(scripts) > 40000 {
			return nil, 0, errors.New("wallet exceeds 40,000 distinct imported scripts")
		}
	}
	return scripts, start, nil
}

func (w *walletState) applyTx(tx *wire.MsgTx, scripts map[string][]walletScript, height int32, hash string, pos int, timestamp int64) {
	txid := tx.TxHash().String()
	records := []walletRecord{}
	record := walletRecord{TxID: txid, BlockHash: hash, BlockIndex: pos, BlockHeight: height,
		BlockTime: timestamp, Time: timestamp, TimeReceived: timestamp, Conflicts: []string{}}
	for _, input := range tx.TxIn {
		key := input.PreviousOutPoint.String()
		credit, ok := w.Credits[key]
		if !ok && height >= 0 {
			credit, ok = w.Recovered[key]
		}
		if ok {
			spend := record
			spend.Category, spend.Amount = "send", -btcutil.Amount(credit.Value).ToBTC()
			spend.Address, spend.Parents = credit.Address, []string{credit.Desc}
			records = append(records, spend)
			delete(w.Credits, key)
		}
	}
	for i, output := range tx.TxOut {
		var matches []walletScript
		for _, script := range scripts[string(output.PkScript)] {
			if height < 0 || height >= script.start {
				matches = append(matches, script)
			}
		}
		if len(matches) == 0 {
			continue
		}
		receive := record
		receive.Category, receive.Address = "receive", matches[0].address
		receive.Amount, receive.Vout = btcutil.Amount(output.Value).ToBTC(), uint32(i)
		for _, match := range matches {
			receive.Parents = append(receive.Parents, match.desc)
		}
		coinbase := blockchain.IsCoinBaseTx(tx)
		if coinbase {
			receive.Category = "generate"
		}
		records = append(records, receive)
		outpoint := wire.OutPoint{Hash: tx.TxHash(), Index: uint32(i)}
		w.Credits[outpoint.String()] = walletCredit{receive.Address, matches[0].desc, txid, uint32(i), output.Value, height, coinbase, matches[0].index}
	}
	if len(records) > 0 {
		var buf bytes.Buffer
		if tx.Serialize(&buf) == nil {
			w.Txs[txid] = walletTx{Hex: hex.EncodeToString(buf.Bytes()), Records: records}
		}
	}
}

func (s *rpcServer) scanWallet(state *walletState, rebuild bool, quit <-chan struct{}) error {
	chain := s.cfg.Chain
	best := chain.BestSnapshot()
	if len(state.Descriptors) == 0 {
		state.Height, state.Tip = best.Height, best.Hash.String()
		return nil
	}
	if !rebuild && state.Tip == best.Hash.String() {
		return nil
	}
	scripts, start, err := s.walletScripts(state.Descriptors)
	if err != nil {
		return err
	}
	orphaned := map[string]walletTx{}
	if !rebuild && state.Tip != "" {
		hash, err := chain.BlockHashByHeight(state.Height)
		if err != nil || hash.String() != state.Tip {
			orphaned = state.Txs
			rebuild = true
		}
	}
	if rebuild || state.Tip == "" {
		state.Txs = make(map[string]walletTx)
		state.Credits = make(map[string]walletCredit)
		state.Tip = ""
	} else {
		start = state.Height + 1
	}
	for height := start; height <= best.Height; height++ {
		select {
		case <-quit:
			return errors.New("wallet scan canceled")
		case <-s.quit:
			return errors.New("node is shutting down")
		default:
		}
		block, err := chain.BlockByHeight(height)
		if err != nil {
			return fmt.Errorf("wallet history unavailable at height %d: %w", height, err)
		}
		header := block.MsgBlock().Header
		if state.Tip != "" && header.PrevBlock.String() != state.Tip {
			return errors.New("chain changed during wallet scan; retry")
		}
		for index, tx := range block.MsgBlock().Transactions {
			state.applyTx(tx, scripts, height, block.Hash().String(), index, header.Timestamp.Unix())
		}
		state.Tip = block.Hash().String()
	}
	endHash, err := chain.BlockHashByHeight(best.Height)
	if err != nil || *endHash != best.Hash || state.Tip != best.Hash.String() {
		return errors.New("chain changed during wallet scan; retry")
	}
	state.Height = best.Height
	if state.Removed == nil {
		state.Removed = make(map[string]walletTx)
	}
	for id, entry := range orphaned {
		if _, ok := state.Txs[id]; !ok {
			state.Removed[id] = entry
		}
	}
	return nil
}

func (s *rpcServer) walletWithMempool(state walletState) (walletState, error) {
	if len(state.Descriptors) == 0 {
		return state, nil
	}
	scripts, _, err := s.walletScripts(state.Descriptors)
	if err != nil {
		return state, err
	}
	// Resolve parents first so a child can spend a just-received output.
	pending := make(map[chainhash.Hash]*btcutil.Tx)
	stamps := make(map[chainhash.Hash]int64)
	for _, entry := range s.cfg.TxMemPool.TxDescs() {
		id := *entry.Tx.Hash()
		pending[id], stamps[id] = entry.Tx, entry.Added.Unix()
	}
	var apply func(chainhash.Hash)
	apply = func(id chainhash.Hash) {
		tx := pending[id]
		if tx == nil {
			return
		}
		delete(pending, id)
		for _, input := range tx.MsgTx().TxIn {
			apply(input.PreviousOutPoint.Hash)
		}
		if _, confirmed := state.Txs[id.String()]; !confirmed {
			state.applyTx(tx.MsgTx(), scripts, -1, "", 0, stamps[id])
		}
	}
	for id := range pending {
		apply(id)
	}
	return state, nil
}
