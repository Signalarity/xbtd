package mining

import (
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

func TestLoadSiftExcluded(t *testing.T) {
	path := filepath.Join(t.TempDir(), "sift.json")
	now := time.Now()
	id := strings.Repeat("a", 64)
	write := func(data string) {
		t.Helper()
		if err := os.WriteFile(path, []byte(data), 0600); err != nil {
			t.Fatal(err)
		}
	}
	write(`{"generated_at":` + formatUnix(now) + `,"excluded":["` + id + `"]}`)
	excluded, err := loadSiftExcluded(path, now)
	if err != nil || len(excluded) != 1 {
		t.Fatalf("valid snapshot: %d exclusions, %v", len(excluded), err)
	}
	write(`{"generated_at":` + formatUnix(now.Add(-3*time.Minute)) + `,"excluded":["` + id + `"]}`)
	if _, err := loadSiftExcluded(path, now); err == nil {
		t.Fatal("stale snapshot accepted")
	}
	write(`{"generated_at":` + formatUnix(now) + `,"excluded":["abc"]}`)
	if _, err := loadSiftExcluded(path, now); err == nil {
		t.Fatal("malformed transaction ID accepted")
	}
}

func formatUnix(when time.Time) string {
	return strconv.FormatInt(when.Unix(), 10)
}
