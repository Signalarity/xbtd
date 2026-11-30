// Copyright (c) 2026 xbtd contributors. ISC license.

package main

import (
	"testing"

	"github.com/btcsuite/btcd/wire/v2"
)

func TestForkProbeResult(t *testing.T) {
	headers := make([]*wire.BlockHeader, xbtForkProbeLength)
	previous := *xbtForkAnchor
	for i := range headers {
		headers[i] = &wire.BlockHeader{PrevBlock: previous}
		previous = headers[i].BlockHash()
	}
	if anchored, complete, matches := forkProbeResult(headers); !anchored || !complete || matches {
		t.Fatal("a contiguous conflicting checkpoint must be classified as another chain")
	}
	if anchored, complete, _ := forkProbeResult(headers[:len(headers)-1]); !anchored || complete {
		t.Fatal("a short reply cannot establish chain identity")
	}
	headers[1].PrevBlock = *xbtForkAnchor
	if anchored, complete, _ := forkProbeResult(headers); !anchored || complete {
		t.Fatal("a discontinuous reply cannot establish chain identity")
	}
	if anchored, complete, _ := forkProbeResult(nil); anchored || complete {
		t.Fatal("an empty reply cannot establish chain identity")
	}
}
