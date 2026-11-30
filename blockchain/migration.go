// Copyright (c) 2026 xbtd contributors. ISC license.
package blockchain

// A migration carries forward a local Knots node's prior validation. It is not
// a proof of historical script validation and must never be advertised as one.
// Only a new, offline, incomplete staging database can be imported. The final
// marker is written after snapshot checks, header validation and window replay.

import (
	"bufio"
	"bytes"
	"container/list"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"hash"
	"io"
	"math"
	"sort"
	"time"

	"github.com/Signalarity/xbtd/database"
	"github.com/btcsuite/btcd/btcutil/v2"
	"github.com/btcsuite/btcd/chainhash/v2"
	"github.com/btcsuite/btcd/txscript/v2"
	"github.com/btcsuite/btcd/wire/v2"
)

var migrationKey = []byte("xbtd-local-knots-migration-v1")

// MigrationInfo stays in the destination database after the source is removed.
type MigrationInfo struct {
	Version       int    `json:"version"`
	Complete      bool   `json:"complete"`
	BaseHash      string `json:"base_hash"`
	BaseHeight    int32  `json:"base_height"`
	ReorgFloor    int32  `json:"reorg_floor"`
	Coins         uint64 `json:"coins"`
	MaxCoinHeight int32  `json:"max_coin_height"`
	TotalSatoshi  int64  `json:"total_satoshi"`
	UTXOHash      string `json:"utxo_hash"`
	SourceClient  string `json:"source_client"`
	ImportedAt    string `json:"imported_at"`
	Trust         string `json:"trust"`
}

type MigrationManifest struct {
	Version      int    `json:"version"`
	Network      string `json:"network"`
	BaseHash     string `json:"base_hash"`
	BaseHeight   int32  `json:"base_height"`
	Coins        uint64 `json:"coins_written"`
	UTXOHash     string `json:"txoutset_hash"`
	ChainTx      uint64 `json:"nchaintx"`
	ChainWork    string `json:"chainwork"`
	ReorgFloor   int32  `json:"reorg_floor"`
	SourceClient string `json:"source_client"`
}

// MigrationWindowBlock contains source undo data in transaction/input order.
type MigrationWindowBlock struct {
	Height int32            `json:"height"`
	Hash   string           `json:"hash"`
	Raw    string           `json:"raw"`
	Spent  []MigrationSpent `json:"spent"`
}
type MigrationSpent struct {
	Amount   int64  `json:"amount"`
	Height   int32  `json:"height"`
	Coinbase bool   `json:"coinbase"`
	Script   string `json:"script"`
}

func ReadMigrationInfo(db database.DB) (*MigrationInfo, error) {
	var info *MigrationInfo
	err := db.View(func(tx database.Tx) error {
		data := tx.Metadata().Get(migrationKey)
		if data == nil {
			return nil
		}
		info = &MigrationInfo{}
		if err := json.Unmarshal(data, info); err != nil {
			return fmt.Errorf("invalid migration metadata: %w", err)
		}
		if info.Version != 1 {
			return fmt.Errorf("unsupported migration metadata version")
		}
		return nil
	})
	return info, err
}
func putMigrationInfo(tx database.Tx, info *MigrationInfo) error {
	data, err := json.Marshal(info)
	if err != nil {
		return err
	}
	return tx.Metadata().Put(migrationKey, data)
}

// readSnapshotVLQ bounds Bitcoin's subtract-one, MSB base-128 encoding.
func readSnapshotVLQ(r io.Reader) (uint64, []byte, error) {
	var n uint64
	var encoded []byte
	for i := 0; i < 10; i++ {
		var b [1]byte
		if _, err := io.ReadFull(r, b[:]); err != nil {
			return 0, nil, err
		}
		if n > math.MaxUint64>>7 {
			return 0, nil, fmt.Errorf("snapshot VARINT overflow")
		}
		n = (n << 7) | uint64(b[0]&127)
		encoded = append(encoded, b[0])
		if b[0]&128 == 0 {
			return n, encoded, nil
		}
		if n == math.MaxUint64 {
			return 0, nil, fmt.Errorf("snapshot VARINT overflow")
		}
		n++
	}
	return 0, nil, fmt.Errorf("snapshot VARINT too long")
}

func readSnapshotCoin(r io.Reader) (*UtxoEntry, error) {
	code, header, err := readSnapshotVLQ(r)
	if err != nil {
		return nil, err
	}
	if code>>1 == 0 || code>>1 > math.MaxInt32 {
		return nil, fmt.Errorf("invalid snapshot coin height")
	}
	amount, amountBytes, err := readSnapshotVLQ(r)
	if err != nil {
		return nil, err
	}
	value := decompressTxOutAmount(amount)
	if value > uint64(btcutil.MaxSatoshi) || compressTxOutAmount(value) != amount {
		return nil, fmt.Errorf("invalid snapshot amount")
	}
	scriptTag, scriptBytes, err := readSnapshotVLQ(r)
	if err != nil {
		return nil, err
	}
	size := scriptTag
	switch {
	case scriptTag < 2:
		size = 20
	case scriptTag < 6:
		size = 32
	default:
		size = scriptTag - 6
	}
	if size > txscript.MaxScriptSize {
		return nil, fmt.Errorf("snapshot script exceeds consensus limit")
	}
	payload := make([]byte, int(size))
	if _, err := io.ReadFull(r, payload); err != nil {
		return nil, err
	}
	raw := append(append(append(header, amountBytes...), scriptBytes...), payload...)
	entry, err := deserializeUtxoEntry(raw)
	if err != nil {
		return nil, err
	}
	if scriptTag >= 2 && scriptTag <= 5 && len(entry.PkScript()) == 0 {
		return nil, fmt.Errorf("invalid compressed public key")
	}
	if isProvablyUnspendableUTXO(entry.PkScript()) {
		return nil, fmt.Errorf("snapshot contains an unspendable output")
	}
	canonical, err := serializeUtxoEntry(entry)
	if err != nil {
		return nil, err
	}
	if scriptTag != 2 && scriptTag != 3 && !bytes.Equal(raw, canonical) {
		return nil, fmt.Errorf("noncanonical snapshot coin encoding")
	}
	return entry, nil
}

func hashMigrationCoin(h hash.Hash, op wire.OutPoint, entry *UtxoEntry) error {
	if err := wire.WriteOutPoint(h, 0, 0, &op); err != nil {
		return err
	}
	code := uint32(entry.BlockHeight()) << 1
	if entry.IsCoinBase() {
		code |= 1
	}
	if err := binary.Write(h, binary.LittleEndian, code); err != nil {
		return err
	}
	return wire.WriteTxOut(h, 0, 0, &wire.TxOut{Value: entry.Amount(), PkScript: entry.PkScript()})
}
func migrationDigest(h hash.Hash) string {
	digest := sha256.Sum256(h.Sum(nil))
	return chainhash.Hash(digest).String()
}

type migrationCoin struct {
	op    wire.OutPoint
	entry *UtxoEntry
}

// ImportKnotsUTXOStream accepts the official compact snapshot v2 format. It
// streams bounded batches and refuses partial/trailing data and duplicate keys.
func (b *BlockChain) ImportKnotsUTXOStream(input io.Reader, progress func(uint64, uint64)) (*MigrationInfo, error) {
	b.chainLock.Lock()
	defer b.chainLock.Unlock()
	if b.bestChain.Tip().height != 0 || b.pruneTarget == 0 || b.indexManager != nil {
		return nil, fmt.Errorf("migration requires a fresh offline pruned database without indexes")
	}
	if info, err := ReadMigrationInfo(b.db); err != nil || info != nil {
		return nil, fmt.Errorf("destination already has migration metadata: %v", err)
	}
	var empty bool
	if err := b.db.View(func(tx database.Tx) error {
		empty = tx.Metadata().Bucket(utxoSetBucketName).Cursor().First() == false
		return nil
	}); err != nil {
		return nil, err
	}
	if !empty {
		return nil, fmt.Errorf("destination UTXO set is not empty")
	}
	info := &MigrationInfo{Version: 1, Trust: "prior historical validation inherited from the user's local Knots node"}
	if err := b.db.Update(func(tx database.Tx) error { return putMigrationInfo(tx, info) }); err != nil {
		return nil, err
	}
	r := bufio.NewReaderSize(input, 1024*1024)
	var magic [5]byte
	var version uint16
	var network uint32
	var base chainhash.Hash
	var count uint64
	if _, err := io.ReadFull(r, magic[:]); err != nil {
		return nil, err
	}
	if magic != [5]byte{'u', 't', 'x', 'o', 255} {
		return nil, fmt.Errorf("not a Knots UTXO snapshot")
	}
	if err := binary.Read(r, binary.LittleEndian, &version); err != nil {
		return nil, err
	}
	if err := binary.Read(r, binary.LittleEndian, &network); err != nil {
		return nil, err
	}
	if version != 2 || network != uint32(b.chainParams.Net) {
		return nil, fmt.Errorf("snapshot version or network mismatch")
	}
	if _, err := io.ReadFull(r, base[:]); err != nil {
		return nil, err
	}
	if err := binary.Read(r, binary.LittleEndian, &count); err != nil {
		return nil, err
	}
	if count == 0 || count > 1_000_000_000 {
		return nil, fmt.Errorf("invalid snapshot UTXO count")
	}
	info.BaseHash = base.String()
	digest := sha256.New()
	var previous chainhash.Hash
	first := true
	batch := make([]migrationCoin, 0, 16384)
	flush := func() error {
		if len(batch) == 0 {
			return nil
		}
		err := b.db.Update(func(tx database.Tx) error {
			bucket := tx.Metadata().Bucket(utxoSetBucketName)
			for _, coin := range batch {
				if err := dbPutUtxoEntry(bucket, coin.op, coin.entry); err != nil {
					return err
				}
			}
			return nil
		})
		batch = batch[:0]
		return err
	}
	for info.Coins < count {
		var txid chainhash.Hash
		if _, err := io.ReadFull(r, txid[:]); err != nil {
			return nil, err
		}
		if !first && bytes.Compare(txid[:], previous[:]) <= 0 {
			return nil, fmt.Errorf("snapshot transaction groups are duplicated or unordered")
		}
		first = false
		previous = txid
		n, err := wire.ReadVarInt(r, 0)
		if err != nil {
			return nil, err
		}
		if n == 0 || n > 500000 || n > count-info.Coins {
			return nil, fmt.Errorf("invalid snapshot group count")
		}
		group := make([]migrationCoin, 0, int(n))
		groupBytes := 0
		for i := uint64(0); i < n; i++ {
			index, err := wire.ReadVarInt(r, 0)
			if err != nil {
				return nil, err
			}
			if index >= math.MaxUint32 {
				return nil, fmt.Errorf("invalid snapshot output index")
			}
			entry, err := readSnapshotCoin(r)
			if err != nil {
				return nil, err
			}
			if info.TotalSatoshi > int64(btcutil.MaxSatoshi)-entry.Amount() {
				return nil, fmt.Errorf("snapshot exceeds monetary supply")
			}
			groupBytes += len(entry.PkScript()) + 64
			if groupBytes > 16*1024*1024 {
				return nil, fmt.Errorf("snapshot group exceeds bounded transaction memory budget")
			}
			info.TotalSatoshi += entry.Amount()
			info.MaxCoinHeight = max(info.MaxCoinHeight, entry.BlockHeight())
			group = append(group, migrationCoin{wire.OutPoint{Hash: txid, Index: uint32(index)}, entry})
		}
		// Core's snapshot cursor order need not be numeric by vout; its canonical
		// txoutset hash explicitly sorts outputs numerically within each txid.
		sort.Slice(group, func(i, j int) bool { return group[i].op.Index < group[j].op.Index })
		for i, coin := range group {
			if i > 0 && group[i-1].op.Index == coin.op.Index {
				return nil, fmt.Errorf("duplicate snapshot outpoint")
			}
			if err := hashMigrationCoin(digest, coin.op, coin.entry); err != nil {
				return nil, err
			}
			batch = append(batch, coin)
			info.Coins++
			if len(batch) == cap(batch) {
				if err := flush(); err != nil {
					return nil, err
				}
				if progress != nil {
					progress(info.Coins, count)
				}
			}
		}
	}
	if _, err := r.ReadByte(); err != io.EOF {
		return nil, fmt.Errorf("snapshot has trailing data or read error: %v", err)
	}
	if err := flush(); err != nil {
		return nil, err
	}
	info.UTXOHash = migrationDigest(digest)
	if err := b.db.Update(func(tx database.Tx) error { return putMigrationInfo(tx, info) }); err != nil {
		return nil, err
	}
	if progress != nil {
		progress(info.Coins, count)
	}
	return info, nil
}

// MigrationUTXOCommitment re-reads the converted database; it does not reuse
// the input-stream hash. This catches conversion omissions before activation.
func (b *BlockChain) MigrationUTXOCommitment() (string, uint64, error) {
	var count uint64
	digest := sha256.New()
	err := b.db.View(func(tx database.Tx) error {
		cursor := tx.Metadata().Bucket(utxoSetBucketName).Cursor()
		var group []migrationCoin
		var previous chainhash.Hash
		first := true
		flush := func() error {
			sort.Slice(group, func(i, j int) bool { return group[i].op.Index < group[j].op.Index })
			for _, coin := range group {
				if err := hashMigrationCoin(digest, coin.op, coin.entry); err != nil {
					return err
				}
				count++
			}
			group = group[:0]
			return nil
		}
		for ok := cursor.First(); ok; ok = cursor.Next() {
			key := cursor.Key()
			if len(key) < 33 {
				return fmt.Errorf("invalid converted UTXO key")
			}
			var txid chainhash.Hash
			copy(txid[:], key[:32])
			if !first && txid != previous {
				if err := flush(); err != nil {
					return err
				}
			}
			first = false
			previous = txid
			index, n := deserializeVLQ(key[32:])
			if n != len(key)-32 || index >= math.MaxUint32 {
				return fmt.Errorf("invalid converted outpoint")
			}
			entry, err := deserializeUtxoEntry(cursor.Value())
			if err != nil {
				return err
			}
			group = append(group, migrationCoin{wire.OutPoint{Hash: txid, Index: uint32(index)}, entry})
		}
		return flush()
	})
	return migrationDigest(digest), count, err
}

// FinalizeKnotsMigration validates the source-bound manifest, all headers, the
// converted UTXO commitment and the retained rollback/replay window. It is only
// called offline against an incomplete staging database.
func (b *BlockChain) FinalizeKnotsMigration(m MigrationManifest, headers io.Reader, window io.Reader, progress func(string, int64)) error {
	b.chainLock.Lock()
	defer b.chainLock.Unlock()
	info, err := ReadMigrationInfo(b.db)
	if err != nil {
		return err
	}
	if info == nil || info.Complete || b.bestChain.Tip().height != 0 || b.pruneTarget == 0 || b.indexManager != nil {
		return fmt.Errorf("destination is not a fresh incomplete migration")
	}
	if m.Version != 1 || m.Network != b.chainParams.Name || m.BaseHash != info.BaseHash || m.Coins != info.Coins || m.UTXOHash != info.UTXOHash || m.BaseHeight < 1 || m.BaseHeight > 10000000 || info.MaxCoinHeight > m.BaseHeight {
		return fmt.Errorf("source manifest does not match the decoded snapshot")
	}
	if m.ReorgFloor < 0 || m.ReorgFloor >= m.BaseHeight {
		return fmt.Errorf("invalid retained window")
	}
	if b.chainParams.Name == "mainnet" && (m.BaseHeight < 961640 || m.BaseHeight-m.ReorgFloor < 288) {
		return fmt.Errorf("mainnet migration requires XBT fork proof and at least 288 retained blocks")
	}
	if m.SourceClient == "" || m.ChainTx == 0 {
		return fmt.Errorf("source provenance or chain transaction count missing")
	}
	parent, err := b.loadMigrationHeaderArchive(m, headers, progress, true, true)
	if err != nil {
		return err
	}
	if progress != nil {
		progress("verify-utxo-database", 0)
	}
	digest, coins, err := b.MigrationUTXOCommitment()
	if err != nil {
		return err
	}
	if digest != m.UTXOHash || coins != m.Coins {
		return fmt.Errorf("converted database UTXO commitment mismatch")
	}
	scanner := bufio.NewScanner(window)
	scanner.Buffer(make([]byte, 64*1024), 512*1024*1024)
	var tipBlock *btcutil.Block
	var windowTxns uint64
	for height := m.ReorgFloor; height <= m.BaseHeight; height++ {
		var item MigrationWindowBlock
		if !scanner.Scan() {
			return fmt.Errorf("window block %d missing or exceeds bounded record size: %v", height, scanner.Err())
		}
		decoder := json.NewDecoder(bytes.NewReader(scanner.Bytes()))
		decoder.DisallowUnknownFields()
		if err := decoder.Decode(&item); err != nil {
			return fmt.Errorf("window block %d: %w", height, err)
		}
		var extra any
		if err := decoder.Decode(&extra); err != io.EOF {
			return fmt.Errorf("window block %d has trailing JSON", height)
		}
		node := parent.Ancestor(height)
		if node == nil || item.Height != height || item.Hash != node.hash.String() {
			return fmt.Errorf("window block identity mismatch at %d", height)
		}
		if len(item.Raw) > wire.MaxBlockPayload*2 {
			return fmt.Errorf("retained block exceeds maximum payload")
		}
		raw, err := hex.DecodeString(item.Raw)
		if err != nil {
			return err
		}
		block, err := DBBlockFromBytes(raw, node.hash)
		if err != nil {
			return err
		}
		block.SetHeight(height)
		canonical, err := block.Bytes()
		if err != nil || len(canonical) != len(raw) {
			return fmt.Errorf("noncanonical retained block")
		}
		if err := CheckBlockSanity(block, b.chainParams.PowLimit, b.timeSource); err != nil {
			return fmt.Errorf("retained block %d: %w", height, err)
		}
		if height > 0 {
			if err := b.checkBlockContext(block, node.parent, BFNone); err != nil {
				return fmt.Errorf("retained context %d: %w", height, err)
			}
		}
		if len(item.Spent) != countSpentOutputs(block) {
			return fmt.Errorf("retained undo count mismatch at %d", height)
		}
		stxos := make([]SpentTxOut, 0, len(item.Spent))
		for _, spent := range item.Spent {
			pk, err := hex.DecodeString(spent.Script)
			if err != nil {
				return err
			}
			if len(pk) > txscript.MaxScriptSize || spent.Height < 1 || spent.Height > height || spent.Amount < 0 || spent.Amount > int64(btcutil.MaxSatoshi) {
				return fmt.Errorf("invalid retained undo coin")
			}
			stxos = append(stxos, SpentTxOut{Amount: spent.Amount, PkScript: pk, Height: spent.Height, IsCoinBase: spent.Coinbase})
		}
		node.status |= statusDataStored
		if err := b.db.Update(func(tx database.Tx) error {
			if err := dbStoreBlock(tx, block); err != nil {
				return err
			}
			if err := dbPutSpendJournalEntry(tx, &node.hash, stxos); err != nil {
				return err
			}
			return dbStoreBlockNode(tx, node)
		}); err != nil {
			return err
		}
		windowTxns += uint64(len(block.MsgBlock().Transactions))
		tipBlock = block
	}
	if scanner.Scan() || scanner.Err() != nil {
		return fmt.Errorf("trailing retained window data or read error: %v", scanner.Err())
	}
	if tipBlock == nil || m.ChainTx < windowTxns {
		return fmt.Errorf("invalid chain transaction count")
	}
	info.BaseHeight = m.BaseHeight
	info.ReorgFloor = m.ReorgFloor
	info.SourceClient = m.SourceClient
	b.bestChain.SetTip(parent)
	b.bestHeader.SetTip(parent)
	b.stateSnapshot = newBestState(parent, uint64(tipBlock.MsgBlock().SerializeSize()), uint64(GetBlockWeight(tipBlock)), uint64(len(tipBlock.MsgBlock().Transactions)), m.ChainTx, CalcPastMedianTime(parent))
	if err := b.db.Update(func(tx database.Tx) error {
		if err := dbPutBestState(tx, b.stateSnapshot, parent.workSum); err != nil {
			return err
		}
		if err := dbPutUtxoStateConsistency(tx, &parent.hash); err != nil {
			return err
		}
		return putMigrationInfo(tx, info) // Still incomplete, including during window validation.
	}); err != nil {
		return err
	}
	b.utxoCache.lastFlushHash = parent.hash
	b.utxoCache.lastFlushTime = time.Now()
	detach, attach := list.New(), list.New()
	for node := parent; node.height > m.ReorgFloor; node = node.parent {
		node.status &^= statusValid
		detach.PushBack(node)
		attach.PushFront(node)
	}
	if progress != nil {
		progress("validate-retained-window", int64(attach.Len()))
	}
	if _, _, _, err := b.verifyReorganizationValidity(detach, attach); err != nil {
		return fmt.Errorf("retained window replay: %w", err)
	}
	if err := b.index.flushToDB(); err != nil {
		return err
	}
	info.Complete = true
	info.ImportedAt = time.Now().UTC().Format(time.RFC3339)
	return b.db.Update(func(tx database.Tx) error { return putMigrationInfo(tx, info) })
}

// VerifyKnotsHeaderArchive independently checks all PoW, difficulty, ancestry,
// activation and checkpoints without importing UTXOs or trusting block bodies.
func (b *BlockChain) VerifyKnotsHeaderArchive(m MigrationManifest, headers io.Reader, progress func(string, int64)) error {
	b.chainLock.Lock()
	defer b.chainLock.Unlock()
	if b.bestChain.Tip().height != 0 || m.Network != b.chainParams.Name || m.BaseHeight < 1 || m.BaseHeight > 10000000 {
		return fmt.Errorf("invalid independent header-check context")
	}
	_, err := b.loadMigrationHeaderArchive(m, headers, progress, false, false)
	return err
}

func (b *BlockChain) loadMigrationHeaderArchive(m MigrationManifest, headers io.Reader, progress func(string, int64), write, trustSource bool) (*blockNode, error) {
	r := bufio.NewReaderSize(headers, 1024*1024)
	var magic [8]byte
	var network, count uint32
	var tipHash chainhash.Hash
	if _, err := io.ReadFull(r, magic[:]); err != nil {
		return nil, err
	}
	if string(magic[:]) != "xbtdhdr1" {
		return nil, fmt.Errorf("invalid header archive")
	}
	if err := binary.Read(r, binary.LittleEndian, &network); err != nil {
		return nil, err
	}
	if err := binary.Read(r, binary.LittleEndian, &count); err != nil {
		return nil, err
	}
	if _, err := io.ReadFull(r, tipHash[:]); err != nil {
		return nil, err
	}
	if network != uint32(b.chainParams.Net) || count != uint32(m.BaseHeight)+1 || tipHash.String() != m.BaseHash {
		return nil, fmt.Errorf("header archive does not match source snapshot")
	}
	var parent *blockNode
	pending := make([]*blockNode, 0, 2000)
	flush := func() error {
		if !write || len(pending) == 0 {
			return nil
		}
		err := b.db.Update(func(tx database.Tx) error {
			for _, node := range pending {
				if err := dbStoreBlockNode(tx, node); err != nil {
					return err
				}
				if err := dbPutBlockIndex(tx, &node.hash, node.height); err != nil {
					return err
				}
			}
			return nil
		})
		pending = pending[:0]
		return err
	}
	for height := int32(0); height <= m.BaseHeight; height++ {
		var header wire.BlockHeader
		if err := header.Deserialize(r); err != nil {
			return nil, fmt.Errorf("header %d: %w", height, err)
		}
		if height == 0 {
			if header.BlockHash() != *b.chainParams.GenesisHash {
				return nil, fmt.Errorf("header archive genesis mismatch")
			}
			parent = b.bestChain.Tip()
			continue
		}
		if header.PrevBlock != parent.hash {
			return nil, fmt.Errorf("discontinuous header archive at %d", height)
		}
		if err := CheckBlockHeaderSanity(&header, b.chainParams.PowLimit, b.timeSource, BFNone); err != nil {
			return nil, fmt.Errorf("header %d sanity: %w", height, err)
		}
		if err := CheckBlockHeaderContext(&header, parent, BFNone, b, false); err != nil {
			return nil, fmt.Errorf("header %d context: %w", height, err)
		}
		node := newBlockNode(&header, parent)
		node.status = statusNone
		if write {
			node.status |= statusHeaderStored
		}
		if trustSource {
			node.status |= statusValid
		}
		// No dirty queue: this offline importer commits the rows explicitly in batches.
		b.index.Lock()
		b.index.addNode(node)
		b.index.Unlock()
		parent = node
		if write {
			pending = append(pending, node)
		}
		if height%2000 == 0 {
			if err := flush(); err != nil {
				return nil, err
			}
			if progress != nil {
				progress("headers", int64(height))
			}
		}
	}
	if _, err := r.ReadByte(); err != io.EOF {
		return nil, fmt.Errorf("header archive contains trailing data")
	}
	if err := flush(); err != nil {
		return nil, err
	}
	if parent.hash.String() != m.BaseHash || fmt.Sprintf("%064x", parent.workSum) != m.ChainWork {
		return nil, fmt.Errorf("header tip or accumulated work mismatch")
	}
	return parent, nil
}
