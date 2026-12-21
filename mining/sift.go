package mining

import (
	"encoding/json"
	"fmt"
	"os"
	"time"

	"github.com/btcsuite/btcd/chainhash/v2"
)

// siftSnapshot is written atomically by the optional Sift scanner. A stale or
// malformed snapshot is ignored, so a stopped scanner cannot stop mining.
type siftSnapshot struct {
	GeneratedAt int64    `json:"generated_at"`
	Excluded    []string `json:"excluded"`
}

const siftSnapshotMaxAge = 2 * time.Minute

func loadSiftExcluded(path string, now time.Time) (map[chainhash.Hash]struct{}, error) {
	if path == "" {
		return nil, nil
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var snapshot siftSnapshot
	if err := json.Unmarshal(data, &snapshot); err != nil {
		return nil, err
	}
	when := time.Unix(snapshot.GeneratedAt, 0)
	if snapshot.GeneratedAt <= 0 || when.After(now.Add(5*time.Second)) || now.Sub(when) > siftSnapshotMaxAge {
		return nil, fmt.Errorf("Sift snapshot is stale or has an invalid timestamp")
	}
	excluded := make(map[chainhash.Hash]struct{}, len(snapshot.Excluded))
	for _, value := range snapshot.Excluded {
		if len(value) != 64 {
			return nil, fmt.Errorf("invalid Sift transaction ID length")
		}
		hash, err := chainhash.NewHashFromStr(value)
		if err != nil {
			return nil, fmt.Errorf("invalid Sift transaction ID: %w", err)
		}
		excluded[*hash] = struct{}{}
	}
	return excluded, nil
}

// SiftLastUpdated lets getblocktemplate refresh its cache when the scanner
// changes the exclusions, even if the mempool has not changed.
func (g *BlkTmplGenerator) SiftLastUpdated() time.Time {
	if g.policy.SiftFilterPath == "" {
		return time.Time{}
	}
	info, err := os.Stat(g.policy.SiftFilterPath)
	if err != nil {
		return time.Time{}
	}
	if time.Since(info.ModTime()) > siftSnapshotMaxAge {
		// Expiring a snapshot also changes the effective mining policy.
		return time.Now()
	}
	return info.ModTime()
}
