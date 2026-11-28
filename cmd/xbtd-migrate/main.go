// Copyright (c) 2026 xbtd contributors. ISC license.
// Offline, source-bound migration helpers. No wallet or network daemon APIs.
package main

import (
	"bufio"
	"encoding/binary"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"time"

	"github.com/Signalarity/xbtd/blockchain"
	"github.com/Signalarity/xbtd/database"
	_ "github.com/Signalarity/xbtd/database/ffldb"
	"github.com/btcsuite/btcd/chaincfg/v2"
	"github.com/btcsuite/btcd/chainhash/v2"
	"github.com/btcsuite/btcd/txscript/v2"
	"github.com/btcsuite/btcd/wire/v2"
)

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, "Migration failed:", err)
		os.Exit(1)
	}
}
func run() error {
	if len(os.Args) < 2 {
		return fmt.Errorf("usage: xbtd-migrate snapshot|headers|finalize|verify [options]")
	}
	command := os.Args[1]
	fs := flag.NewFlagSet(command, flag.ContinueOnError)
	network := fs.String("network", "mainnet", "mainnet, testnet4, or regtest")
	path := fs.String("db", "", "fresh destination ffldb path")
	snapshot := fs.String("snapshot", "", "official Knots snapshot v2 file or named pipe")
	report := fs.String("report", "", "write JSON report here")
	manifest := fs.String("manifest", "", "source manifest JSON")
	headers := fs.String("headers", "", "header archive path")
	window := fs.String("window", "", "retained blocks/undo JSON stream")
	peer := fs.String("peer", "127.0.0.1:8333", "local source Knots P2P address")
	tip := fs.String("tip", "", "source snapshot block hash")
	height := fs.Int("height", 0, "source snapshot height")
	retain := fs.Int("retain", 288, "retained rollback depth")
	fork := fs.Int("blake2bheight", 20, "regtest-only activation height")
	if err := fs.Parse(os.Args[2:]); err != nil {
		return err
	}
	var params chaincfg.Params
	switch *network {
	case "mainnet":
		params = chaincfg.MainNetParams
	case "testnet4":
		params = chaincfg.TestNet4Params
	case "regtest":
		params = chaincfg.RegressionNetParams
		params.Blake2bHeight = int32(*fork)
		params.Blake2bTargetShift = 20
		params.Blake2bHeadline = "xbtd isolated compatibility test"
		params.RdtsExpiryTime = 1819756800
	default:
		return fmt.Errorf("unsupported network")
	}
	if command == "headers" {
		hash, err := chainhash.NewHashFromStr(*tip)
		if err != nil {
			return err
		}
		if *height < 1 || *height > 10000000 || *retain < 1 || *retain > 10000 || *headers == "" || *report == "" {
			return fmt.Errorf("invalid headers export options")
		}
		return collectHeaders(&params, *peer, *hash, int32(*height), int32(*retain), *headers, *report)
	}
	if *path == "" && command != "headers-check" {
		return fmt.Errorf("--db is required")
	}
	var db database.DB
	var err error
	if command == "headers-check" {
		temp, err := os.MkdirTemp("", "xbtd-header-check-")
		if err != nil {
			return err
		}
		defer os.RemoveAll(temp)
		*path = filepath.Join(temp, "headers-db")
	}

	if command == "snapshot" || command == "headers-check" {
		if _, err := os.Lstat(*path); !os.IsNotExist(err) {
			return fmt.Errorf("snapshot destination must not exist")
		}
		if err := os.MkdirAll(filepath.Dir(*path), 0700); err != nil {
			return err
		}
		db, err = database.Create("ffldb", *path, params.Net)
	} else {
		db, err = database.Open("ffldb", *path, params.Net)
	}
	if err != nil {
		return err
	}
	defer db.Close()
	chain, err := blockchain.New(&blockchain.Config{DB: db, ChainParams: &params, Checkpoints: params.Checkpoints,
		TimeSource: blockchain.NewMedianTime(), SigCache: txscript.NewSigCache(10000), HashCache: txscript.NewHashCache(10000),
		Prune: 1536 * 1024 * 1024, UtxoCacheMaxSize: 64 * 1024 * 1024, OfflineMigration: true})
	if err != nil {
		return err
	}
	switch command {
	case "headers-check":
		var m blockchain.MigrationManifest
		if err := readJSON(*manifest, &m); err != nil {
			return err
		}
		in, err := os.Open(*headers)
		if err != nil {
			return err
		}
		defer in.Close()
		if err := chain.VerifyKnotsHeaderArchive(m, in, func(stage string, current int64) { event(stage, current, int64(m.BaseHeight)) }); err != nil {
			return err
		}
		return writeJSON(*report, map[string]any{"headers_verified": true, "height": m.BaseHeight, "hash": m.BaseHash, "chainwork": m.ChainWork})
	case "snapshot":
		if *snapshot == "" || *report == "" {
			return fmt.Errorf("--snapshot and --report are required")
		}
		in, err := os.Open(*snapshot)
		if err != nil {
			return err
		}
		defer in.Close()
		event("ready-for-snapshot", 0, 0)
		info, err := chain.ImportKnotsUTXOStream(in, func(current, total uint64) { event("utxos", int64(current), int64(total)) })
		if err != nil {
			return err
		}
		return writeJSON(*report, info)
	case "finalize":
		var m blockchain.MigrationManifest
		if err := readJSON(*manifest, &m); err != nil {
			return err
		}
		h, err := os.Open(*headers)
		if err != nil {
			return err
		}
		defer h.Close()
		w, err := os.Open(*window)
		if err != nil {
			return err
		}
		defer w.Close()
		if err := chain.FinalizeKnotsMigration(m, h, w, func(stage string, current int64) { event(stage, current, 0) }); err != nil {
			return err
		}
		info, err := blockchain.ReadMigrationInfo(db)
		if err != nil {
			return err
		}
		return writeJSON(*report, info)
	case "verify":
		info, err := blockchain.ReadMigrationInfo(db)
		if err != nil {
			return err
		}
		if info == nil || !info.Complete {
			return fmt.Errorf("migration is not complete")
		}
		digest, count, err := chain.MigrationUTXOCommitment()
		if err != nil {
			return err
		}
		return writeJSON(*report, map[string]any{"migration": info, "current_utxo_hash": digest, "coins": count, "tip": chain.BestSnapshot().Hash.String(), "height": chain.BestSnapshot().Height})
	default:
		return fmt.Errorf("unknown command %s", command)
	}
}
func event(stage string, current, total int64) {
	data, _ := json.Marshal(map[string]any{"stage": stage, "current": current, "total": total})
	fmt.Fprintln(os.Stderr, string(data))
}
func writeJSON(path string, value any) error {
	if path == "" {
		return fmt.Errorf("report path required")
	}
	data, err := json.MarshalIndent(value, "", "  ")
	if err != nil {
		return err
	}
	f, err := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return err
	}
	if _, err = f.Write(append(data, '\n')); err != nil {
		f.Close()
		return err
	}
	return f.Close()
}
func readJSON(path string, value any) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return err
	}
	if !info.Mode().IsRegular() || info.Size() > 1024*1024 {
		return fmt.Errorf("manifest must be a bounded regular JSON file")
	}
	dec := json.NewDecoder(io.LimitReader(f, 1024*1024))
	dec.DisallowUnknownFields()
	if err := dec.Decode(value); err != nil {
		return err
	}
	var trailing any
	if err := dec.Decode(&trailing); err != io.EOF {
		return fmt.Errorf("manifest contains trailing data")
	}
	return nil
}

type headerTail struct {
	Height int32  `json:"height"`
	Hash   string `json:"hash"`
}

func collectHeaders(p *chaincfg.Params, address string, tip chainhash.Hash, height, retain int32, out, report string) error {
	host, portText, err := net.SplitHostPort(address)
	if err != nil {
		return err
	}
	ip := net.ParseIP(host)
	if ip == nil || !ip.IsLoopback() {
		return fmt.Errorf("source P2P connection must be a loopback IP")
	}
	port, err := strconv.ParseUint(portText, 10, 16)
	if err != nil {
		return err
	}
	conn, err := net.DialTimeout("tcp", address, 10*time.Second)
	if err != nil {
		return err
	}
	defer conn.Close()
	send := func(msg wire.Message) error {
		conn.SetWriteDeadline(time.Now().Add(30 * time.Second))
		return wire.WriteMessage(conn, msg, wire.ProtocolVersion, p.Net)
	}
	services := wire.SFNodeWitness | wire.ServiceFlag(1<<28)
	version := wire.NewMsgVersion(wire.NewNetAddressIPPort(net.ParseIP("127.0.0.1"), 0, services), wire.NewNetAddressIPPort(ip, uint16(port), 0), uint64(time.Now().UnixNano()), 0)
	version.UserAgent = "/"
	version.Services = services
	version.DisableRelayTx = true
	if err := version.AddUserAgent("xbtd-migrate", "0.1"); err != nil {
		return err
	}
	if err := send(version); err != nil {
		return err
	}
	receivedVersion, ready := false, false
	read := func() (wire.Message, error) {
		conn.SetReadDeadline(time.Now().Add(60 * time.Second))
		for skipped := 0; skipped < 1000; skipped++ {
			msg, _, err := wire.ReadMessage(conn, wire.ProtocolVersion, p.Net)
			if err == wire.ErrUnknownMessage {
				continue
			}
			return msg, err
		}
		return nil, fmt.Errorf("excessive unsupported source messages")
	}

	for !ready {
		msg, err := read()
		if err != nil {
			return err
		}
		switch v := msg.(type) {
		case *wire.MsgVersion:
			if receivedVersion {
				return fmt.Errorf("duplicate source version")
			}
			receivedVersion = true
			if err := send(wire.NewMsgVerAck()); err != nil {
				return err
			}
		case *wire.MsgVerAck:
			ready = receivedVersion
		case *wire.MsgPing:
			if err := send(wire.NewMsgPong(v.Nonce)); err != nil {
				return err
			}
		case *wire.MsgReject:
			return fmt.Errorf("source rejected handshake: %s", v.Reason)
		}
	}
	file, err := os.OpenFile(out, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return err
	}
	defer file.Close()
	writer := bufio.NewWriterSize(file, 1024*1024)
	if _, err := writer.WriteString("xbtdhdr1"); err != nil {
		return err
	}
	for _, v := range []uint32{uint32(p.Net), uint32(height) + 1} {
		if err := binary.Write(writer, binary.LittleEndian, v); err != nil {
			return err
		}
	}
	if _, err := writer.Write(tip[:]); err != nil {
		return err
	}
	if err := p.GenesisBlock.Header.Serialize(writer); err != nil {
		return err
	}
	previous := *p.GenesisHash
	current := int32(0)
	tail := make([]headerTail, 0, retain+1)
	request := func() error {
		get := wire.NewMsgGetHeaders()
		get.HashStop = tip
		if err := get.AddBlockLocatorHash(&previous); err != nil {
			return err
		}
		return send(get)
	}
	if err := request(); err != nil {
		return err
	}
	for current < height {
		msg, err := read()
		if err != nil {
			return err
		}
		switch v := msg.(type) {
		case *wire.MsgPing:
			if err := send(wire.NewMsgPong(v.Nonce)); err != nil {
				return err
			}
		case *wire.MsgReject:
			return fmt.Errorf("source rejected header request: %s", v.Reason)
		case *wire.MsgHeaders:
			if len(v.Headers) == 0 {
				return fmt.Errorf("source did not provide the pinned snapshot header chain")
			}
			for _, h := range v.Headers {
				if h.PrevBlock != previous {
					return fmt.Errorf("source header chain is discontinuous")
				}
				current++
				previous = h.BlockHash()
				if err := h.Serialize(writer); err != nil {
					return err
				}
				if current >= height-retain {
					tail = append(tail, headerTail{current, previous.String()})
				}
				if current == height {
					break
				}
			}
			event("headers-export", int64(current), int64(height))
			if current < height {
				if err := request(); err != nil {
					return err
				}
			}
		}
	}
	if previous != tip {
		return fmt.Errorf("source header chain no longer matches the snapshot")
	}
	if err := writer.Flush(); err != nil {
		return err
	}
	if err := file.Sync(); err != nil {
		return err
	}
	// Retain genesis too when it is the floor of a small test chain.
	if height-retain <= 0 {
		tail = append([]headerTail{{0, p.GenesisHash.String()}}, tail...)
	}
	return writeJSON(report, map[string]any{"base_hash": tip.String(), "base_height": height, "blocks": tail})
}
