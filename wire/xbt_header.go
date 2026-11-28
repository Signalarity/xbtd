// Copyright (c) 2026 xbtd contributors
// Use of this source code is governed by the ISC license.
package wire

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"github.com/btcsuite/btcd/chainhash/v2"
	"golang.org/x/crypto/blake2b"
	"io"
)

const HeaderV2Flag uint32 = 0x80000000
const LegacyBlockHeaderPayload = 80

// XBTHeader is the 84-byte BLAKE2b extension. Integer arrays use wire byte order.
type XBTHeader struct {
	Nonce2           uint32
	Nonce3           uint32
	ExtraNonce       [16]byte
	TimeOffset       uint32
	TxCount          uint16
	Flags            uint8
	XorMaskClearBits uint8
	XorKey           [16]byte
	Height           int32
	MergeMiningRight chainhash.Hash
}

func (h *BlockHeader) SerializeSize() int {
	if h.HeaderV2 {
		return MaxBlockHeaderPayload
	}
	return LegacyBlockHeaderPayload
}
func (h *BlockHeader) CompleteVersion() uint32 {
	v := uint32(h.Version) &^ HeaderV2Flag
	if h.HeaderV2 {
		v |= HeaderV2Flag
	}
	return v
}
func taggedXBT(tag string, data ...[]byte) []byte {
	t := sha256.Sum256([]byte(tag))
	s := sha256.New()
	s.Write(t[:])
	s.Write(t[:])
	for _, d := range data {
		s.Write(d)
	}
	return s.Sum(nil)
}
func xbtU32(n uint32) []byte { var b [4]byte; binary.LittleEndian.PutUint32(b[:], n); return b[:] }
func reverseXBT(b []byte) []byte {
	out := make([]byte, len(b))
	for i := range b {
		out[len(b)-1-i] = b[i]
	}
	return out
}
func (h *BlockHeader) blake2bHash() chainhash.Hash {
	x := &h.XBT
	mask := make([]byte, 32)
	if x.XorKey != [16]byte{} {
		copy(mask, taggedXBT("Bitcoin block hash PoW XOR mask", x.XorKey[:]))
		n := int(x.XorMaskClearBits) / 8
		clear(mask[:n])
		mask[n] &= 0xff >> uint(x.XorMaskClearBits%8)
	}
	prev := reverseXBT(h.PrevBlock[:])
	hidden := taggedXBT("Bitcoin prevblock header, hashed", prev)
	timeOnWire := uint32(h.Timestamp.Unix())
	if x.Flags&4 != 0 {
		timeOnWire -= x.TimeOffset
	}
	h1 := taggedXBT("Bitcoin block header 1", xbtU32(h.CompleteVersion()), prev, xbtU32(uint32(x.Height)), h.MerkleRoot[:], xbtU32(timeOnWire), []byte{0}, xbtU32(h.Bits), xbtU32(uint32(x.TxCount)), []byte{x.Flags, x.XorMaskClearBits}, taggedXBT("Bitcoin block hash PoW XOR key", x.XorKey[:]))
	h2 := taggedXBT("Merge-mining hook", h1, make([]byte, 32), x.MergeMiningRight[:])
	h1input := append(append(append([]byte{}, make([]byte, 4)...), h2...), x.ExtraNonce[:]...)
	first := blake2b.Sum256(h1input)
	var asic bytes.Buffer
	switch x.Flags & 3 {
	case 3:
		asic.Write(make([]byte, 32))
		fallthrough
	case 2:
		asic.Write(make([]byte, 48))
		asic.Write(h2)
		asic.Write(xbtU32(h.Nonce))
		asic.Write(xbtU32(x.Nonce2))
		asic.Write(xbtU32(x.TimeOffset))
		asic.Write(xbtU32(x.Nonce3))
		asic.Write(first[:])
	case 0:
		clear(hidden[:6])
		asic.Write(hidden)
		asic.Write(xbtU32(h.Nonce))
		asic.Write(xbtU32(x.Nonce2))
		asic.Write(xbtU32(x.TimeOffset))
		asic.Write(xbtU32(x.Nonce3))
		asic.Write(first[:])
	case 1:
		asic.Write(xbtU32(h.Nonce))
		asic.Write(xbtU32(x.Nonce2))
		asic.Write(xbtU32(x.Nonce3))
		asic.Write(xbtU32(x.TimeOffset))
		asic.Write(first[:])
		asic.Write(h2)
	}
	second := blake2b.Sum256(asic.Bytes())
	var result chainhash.Hash
	for i := range second {
		result[31-i] = second[i] ^ mask[i]
	}
	return result
}
func (h *BlockHeader) readXBT(r io.Reader) error { return binary.Read(r, binary.LittleEndian, &h.XBT) }
func (h *BlockHeader) writeXBT(w io.Writer) error {
	return binary.Write(w, binary.LittleEndian, &h.XBT)
}
