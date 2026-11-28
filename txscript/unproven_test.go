// Cases transcribed from Knots script_DatacarrierBytes_verified_keys at the
// pinned reference commit. Original expectations are independent of this port.
package txscript

import (
	"bytes"
	"testing"
)

func keyRange(last, size int) map[string]struct{} {
	m := map[string]struct{}{}
	for i := 1; i <= last; i++ {
		m[string(bytes.Repeat([]byte{byte(i)}, size))] = struct{}{}
	}
	return m
}
func multisigFixture(n, m, size int, decoy bool) ([]byte, [][]byte) {
	b := NewScriptBuilder()
	if decoy {
		b.AddOp(OP_1).AddOp(OP_NOTIF)
		for i := 0; i < n-1; i++ {
			b.AddOp(OP_CHECKSIG)
		}
		b.AddOp(OP_ENDIF)
		for i := 0; i < (n-1)/2; i++ {
			b.AddOp(OP_2DROP)
		}
		if (n-1)%2 != 0 {
			b.AddOp(OP_DROP)
		}
	}
	b.AddInt64(int64(m))
	for i := 1; i <= n; i++ {
		b.AddData(bytes.Repeat([]byte{byte(i)}, size))
	}
	b.AddInt64(int64(n)).AddOp(OP_CHECKMULTISIG)
	s, _ := b.Script()
	w := [][]byte{nil}
	signatures := m
	if decoy {
		signatures = n
	}
	for i := 0; i < signatures; i++ {
		w = append(w, bytes.Repeat([]byte{1}, 72))
	}
	w = append(w, s)
	return s, w
}
func TestKnotsVerifiedKeyAccounting(t *testing.T) {
	poc, w := multisigFixture(15, 1, 33, true)
	for _, tc := range []struct {
		name string
		keys map[string]struct{}
		want int
	}{
		{"static", nil, 0}, {"one real", keyRange(1, 33), 132}, {"none real", map[string]struct{}{}, 165},
		{"all real", keyRange(15, 33), 0}, {"five real", keyRange(5, 33), 0}, {"four real", keyRange(4, 33), 33},
		{"wrong encoding", keyRange(1, 32), 165},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if got := UnprovenPubkeyBytes(poc, w, tc.keys); got != tc.want {
				t.Fatalf("got %d want Knots %d", got, tc.want)
			}
		})
	}
	for _, tc := range []struct{ n, want int }{{1, 0}, {16, 165}, {17, 198}, {20, 297}} {
		s, w := multisigFixture(tc.n, 1, 33, true)
		if got := UnprovenPubkeyBytes(s, w, keyRange(1, 33)); got != tc.want {
			t.Fatalf("n=%d got %d want %d", tc.n, got, tc.want)
		}
	}
	s, w := multisigFixture(15, 1, 65, true)
	if got := UnprovenPubkeyBytes(s, w, keyRange(1, 65)); got != 975 {
		t.Fatalf("uncompressed witness keys: got %d want 975", got)
	}
	for _, n := range []int{127, 128} {
		b := NewScriptBuilder()
		for i := 1; i <= n; i++ {
			b.AddData(bytes.Repeat([]byte{byte(i)}, 32))
			if i == 1 {
				b.AddOp(OP_CHECKSIG)
			} else {
				b.AddOp(OP_CHECKSIGADD)
			}
		}
		b.AddInt64(int64(n)).AddOp(OP_NUMEQUAL)
		s, _ := b.Script()
		var w [][]byte
		for i := 0; i < n; i++ {
			w = append(w, bytes.Repeat([]byte{1}, 64))
		}
		w = append(w, s, make([]byte, 33))
		if got := UnprovenPubkeyBytes(s, w, keyRange(117, 32)); got != max(0, (n-117)*32-330) {
			t.Fatalf("multi-a n=%d got %d", n, got)
		}
	}
}
