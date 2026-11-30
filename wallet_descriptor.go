// Copyright (c) 2026 xbtd contributors. ISC license.

package main

import (
	"bytes"
	"encoding/binary"
	"fmt"
	"strconv"
	"strings"

	"github.com/btcsuite/btcd/address/v2"
	"github.com/btcsuite/btcd/address/v2/base58"
	"github.com/btcsuite/btcd/btcutil/v2/hdkeychain"
	"github.com/btcsuite/btcd/chaincfg/v2"
	"github.com/btcsuite/btcd/chainhash/v2"
	"github.com/btcsuite/btcd/txscript/v2"
)

const descriptorInput = "0123456789()[],'/*abcdefgh@:$%{}IJKLMNOPQRSTUVWXYZ&+-.;<=>?!^_|~ijklmnopqrstuvwxyzABCDEFGH`#\"\\ "
const descriptorOutput = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"

func walletDescriptorChecksum(body string) (string, error) {
	check := uint64(1)
	step := func(value uint64) {
		top := check >> 35
		check = ((check & 0x7ffffffff) << 5) ^ value
		for i, generator := range []uint64{0xf5dee51989, 0xa9fdca3312, 0x1bab10e32d, 0x3706b1677a, 0x644d626ffd} {
			if top>>i&1 != 0 {
				check ^= generator
			}
		}
	}
	group, count := 0, 0
	for _, ch := range body {
		index := strings.IndexRune(descriptorInput, ch)
		if index < 0 {
			return "", fmt.Errorf("invalid descriptor character")
		}
		step(uint64(index & 31))
		group = group*3 + index>>5
		count++
		if count == 3 {
			step(uint64(group))
			group, count = 0, 0
		}
	}
	if count > 0 {
		step(uint64(group))
	}
	for i := 0; i < 8; i++ {
		step(0)
	}
	check ^= 1
	var result [8]byte
	for i := range result {
		result[i] = descriptorOutput[(check>>uint(5*(7-i)))&31]
	}
	return string(result[:]), nil
}

type walletScript struct {
	address string
	desc    string
	start   int32
	index   uint32
}

func descriptorScripts(desc string, first, last uint32, params *chaincfg.Params) (string, [][]byte, []string, error) {
	body, checksum, hasChecksum := strings.Cut(desc, "#")
	expected, err := walletDescriptorChecksum(body)
	if err != nil || !hasChecksum || checksum != expected {
		return "", nil, nil, fmt.Errorf("descriptor checksum is missing or incorrect")
	}
	if strings.HasPrefix(body, "addr(") && strings.HasSuffix(body, ")") && first == 0 && last == 0 {
		decoded, err := address.DecodeAddress(body[5:len(body)-1], params)
		if err != nil || !decoded.IsForNet(params) {
			return "", nil, nil, fmt.Errorf("invalid address for this network")
		}
		script, err := txscript.PayToAddrScript(decoded)
		return desc, [][]byte{script}, []string{decoded.EncodeAddress()}, err
	}
	if !strings.HasPrefix(body, "wpkh(") || !strings.HasSuffix(body, ")") || first > last || last > 19999 {
		return "", nil, nil, fmt.Errorf("expected a checksummed wpkh extended public key descriptor or addr descriptor")
	}
	key, _, _, err := walletDescriptorKey(body, params)
	if err != nil {
		return "", nil, nil, err
	}
	scripts := make([][]byte, 0, last-first+1)
	addresses := make([]string, 0, last-first+1)
	for index := first; index <= last; index++ {
		child, err := key.Derive(index)
		if err != nil {
			return "", nil, nil, err
		}
		pub, err := child.ECPubKey()
		if err != nil {
			return "", nil, nil, err
		}
		addr, err := address.NewAddressWitnessPubKeyHash(address.Hash160(pub.SerializeCompressed()), params)
		if err != nil {
			return "", nil, nil, err
		}
		script, err := txscript.PayToAddrScript(addr)
		if err != nil {
			return "", nil, nil, err
		}
		scripts = append(scripts, script)
		addresses = append(addresses, addr.EncodeAddress())
	}
	return desc, scripts, addresses, nil
}

func walletDescriptorKey(body string, params *chaincfg.Params) (*hdkeychain.ExtendedKey, string, []uint32, error) {
	if !strings.HasPrefix(body, "wpkh(") || !strings.HasSuffix(body, ")") {
		return nil, "", nil, fmt.Errorf("expected a native SegWit extended public key")
	}
	keySpec := body[5 : len(body)-1]
	var origin string
	if strings.HasPrefix(keySpec, "[") {
		end := strings.IndexByte(keySpec, ']')
		if end < 0 {
			return nil, "", nil, fmt.Errorf("invalid descriptor key origin")
		}
		origin = keySpec[1:end]
		keySpec = keySpec[end+1:]
	}
	parts := strings.Split(keySpec, "/")
	key, err := hdkeychain.NewKeyFromString(parts[0])
	if err != nil || key.IsPrivate() || !key.IsForNet(params) || len(parts) < 2 || parts[len(parts)-1] != "*" {
		return nil, "", nil, fmt.Errorf("expected a ranged xpub or tpub for this network")
	}
	var path []uint32
	for _, part := range parts[1 : len(parts)-1] {
		index, err := strconv.ParseUint(part, 10, 31)
		if err != nil {
			return nil, "", nil, fmt.Errorf("only unhardened derivation is supported after the extended public key")
		}
		path = append(path, uint32(index))
		key, err = key.Derive(uint32(index))
		if err != nil {
			return nil, "", nil, err
		}
	}
	return key, origin, path, nil
}

type normalizedWalletDescriptor struct {
	Descriptor string `json:"desc"`
	Internal   bool   `json:"internal"`
	Ranged     bool   `json:"ranged"`
}

func normalizeWalletKey(text string, params *chaincfg.Params, account bool) (string, error) {
	data := base58.Decode(text)
	if len(data) != 82 {
		return "", fmt.Errorf("expected an extended public key, native SegWit descriptor, or address")
	}
	check := chainhash.DoubleHashB(data[:78])
	if !bytes.Equal(data[78:], check[:4]) {
		return "", fmt.Errorf("extended key checksum is incorrect")
	}
	version := binary.BigEndian.Uint32(data[:4])
	canonical := binary.BigEndian.Uint32(params.HDPublicKeyID[:])
	if version != canonical {
		const xpub, tpub = 0x0488b21e, 0x043587cf
		const zpub, vpub = 0x04b24746, 0x045f1cf6
		if !(version == zpub && canonical == xpub || version == vpub && canonical == tpub) {
			return "", fmt.Errorf("expected an xpub or zpub for mainnet, or a tpub or vpub for a test network")
		}
		copy(data[:4], params.HDPublicKeyID[:])
		check = chainhash.DoubleHashB(data[:78])
		copy(data[78:], check[:4])
	}
	if account && data[4] != 3 {
		return "", fmt.Errorf("a standalone key must be a BIP84 account key at depth 3; use a descriptor to specify another path")
	}
	key, err := hdkeychain.NewKeyFromString(base58.Encode(data))
	if err != nil || key.IsPrivate() || !key.IsForNet(params) {
		return "", fmt.Errorf("invalid extended public key for this network")
	}
	return key.String(), nil
}

func normalizeWalletImport(text string, params *chaincfg.Params) ([]normalizedWalletDescriptor, error) {
	text = strings.TrimSpace(text)
	if len(text) == 0 || len(text) > 1024 {
		return nil, fmt.Errorf("enter one public descriptor, extended key, or address")
	}
	body, checksum, hasChecksum := strings.Cut(text, "#")
	if hasChecksum {
		expected, err := walletDescriptorChecksum(body)
		if err != nil || checksum != expected {
			return nil, fmt.Errorf("descriptor checksum is incorrect")
		}
	}
	if strings.HasPrefix(body, "wpkh(") && strings.HasSuffix(body, ")") {
		spec := body[5 : len(body)-1]
		var origin string
		if strings.HasPrefix(spec, "[") {
			end := strings.IndexByte(spec, ']')
			if end < 0 {
				return nil, fmt.Errorf("invalid descriptor key origin")
			}
			origin, spec = spec[:end+1], spec[end+1:]
		}
		key, path, present := strings.Cut(spec, "/")
		if !present {
			return nil, fmt.Errorf("the public key descriptor must include a ranged derivation ending in /*")
		}
		normalized, err := normalizeWalletKey(key, params, false)
		if err != nil {
			return nil, err
		}
		body = "wpkh(" + origin + normalized + "/" + path + ")"
	} else if !strings.HasPrefix(body, "addr(") {
		if strings.ContainsAny(body, "()") {
			return nil, fmt.Errorf("this wallet supports native SegWit wpkh descriptors and single-address addr descriptors")
		}
		if addr, err := address.DecodeAddress(body, params); err == nil && addr.IsForNet(params) {
			body = "addr(" + addr.EncodeAddress() + ")"
		} else {
			key, err := normalizeWalletKey(body, params, true)
			if err != nil {
				return nil, err
			}
			body = "wpkh(" + key + "/<0;1>/*)"
		}
	}
	bodies := []string{body}
	if strings.Count(body, "<0;1>") == 1 {
		bodies = []string{strings.Replace(body, "<0;1>", "0", 1), strings.Replace(body, "<0;1>", "1", 1)}
	}
	descriptors := make([]normalizedWalletDescriptor, 0, len(bodies))
	for i, body := range bodies {
		checksum, err := walletDescriptorChecksum(body)
		if err != nil {
			return nil, err
		}
		desc := body + "#" + checksum
		if _, _, _, err := descriptorScripts(desc, 0, 0, params); err != nil {
			return nil, err
		}
		descriptors = append(descriptors, normalizedWalletDescriptor{desc, i == 1, strings.HasPrefix(body, "wpkh(")})
	}
	return descriptors, nil
}
