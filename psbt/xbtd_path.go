package psbt

import (
	"bytes"
	"encoding/binary"
)

// BIP174 proprietary key: identifier "xbtd", subtype 1.
var xbtdPathKey = []byte{0xfc, 4, 'x', 'b', 't', 'd', 1}

// NewXbtdPathHint records a BIP84 branch and index for a descriptor without
// key origin metadata. A signer must verify the derived script separately.
func NewXbtdPathHint(branch, index uint32) *Unknown {
	value := make([]byte, 8)
	binary.LittleEndian.PutUint32(value, branch)
	binary.LittleEndian.PutUint32(value[4:], index)
	return &Unknown{Key: bytes.Clone(xbtdPathKey), Value: value}
}

// XbtdPathHint reads an xbtd path hint from an input or output.
func XbtdPathHint(fields []*Unknown) (branch, index uint32, ok bool) {
	for _, field := range fields {
		if bytes.Equal(field.Key, xbtdPathKey) && len(field.Value) == 8 {
			return binary.LittleEndian.Uint32(field.Value),
				binary.LittleEndian.Uint32(field.Value[4:]), true
		}
	}
	return 0, 0, false
}
