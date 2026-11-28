package wire

import (
	"bytes"
	"encoding/hex"
	"encoding/json"
	"os"
	"testing"
)

func TestXBTHashVectors(t *testing.T) {
	raw, err := os.ReadFile("testdata/xbt_header_v2.json")
	if err != nil {
		t.Fatal(err)
	}
	var data struct {
		Headers []struct {
			Serialized string `json:"serialized"`
			Hash       string `json:"block_hash"`
		} `json:"headers"`
	}
	if err = json.Unmarshal(raw, &data); err != nil {
		t.Fatal(err)
	}
	if len(data.Headers) == 0 {
		t.Fatal("missing independent vectors")
	}
	for n, v := range data.Headers {
		b, err := hex.DecodeString(v.Serialized)
		if err != nil {
			t.Fatal(err)
		}
		var h BlockHeader
		if err = h.Deserialize(bytes.NewReader(b)); err != nil {
			t.Fatal(err)
		}
		if !h.HeaderV2 || h.SerializeSize() != 164 {
			t.Fatalf("vector %d header type", n)
		}
		var out bytes.Buffer
		if err = h.Serialize(&out); err != nil {
			t.Fatal(err)
		}
		if !bytes.Equal(out.Bytes(), b) {
			t.Fatalf("vector %d roundtrip", n)
		}
		if h.BlockHash().String() != v.Hash {
			t.Fatalf("vector %d hash got %s want %s", n, h.BlockHash(), v.Hash)
		}
	}
}
