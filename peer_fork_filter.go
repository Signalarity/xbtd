// Copyright (c) 2026 xbtd contributors. ISC license.

package main

import (
	"time"

	"github.com/btcsuite/btcd/chaincfg/v2"
	"github.com/btcsuite/btcd/chainhash/v2"
	"github.com/btcsuite/btcd/wire/v2"
)

var (
	xbtForkAnchor, _     = chainhash.NewHashFromStr(chaincfg.XBTMainNetSharedHash)
	xbtForkCheckpoint, _ = chainhash.NewHashFromStr(chaincfg.XBTMainNetForkHash)
)

const xbtForkProbeLength = chaincfg.XBTMainNetForkHeight - chaincfg.XBTMainNetSharedHeight
const xbtForkProofTimeout = 30 * time.Second

func (sp *serverPeer) probeInboundFork() *time.Timer {
	if sp.server.chain == nil || sp.server.chainParams == nil ||
		sp.server.chainParams.Net != wire.MainNet || !sp.Inbound() ||
		sp.server.chain.BestSnapshot().Height < chaincfg.XBTMainNetForkHeight {
		return nil
	}
	sp.forkProbePending.Store(true)
	msg := wire.NewMsgGetHeaders()
	msg.BlockLocatorHashes = []*chainhash.Hash{xbtForkAnchor}
	msg.HashStop = *xbtForkCheckpoint
	sp.QueueMessage(msg, nil)
	return time.AfterFunc(xbtForkProofTimeout, func() {
		if sp.forkProbePending.Swap(false) && sp.Connected() {
			sp.server.inboundProofTimeouts.Add(1)
			sp.disconnectUnverifiedInbound("XBT fork checkpoint proof timed out", 5*time.Minute)
		}
	})
}

func (sp *serverPeer) disconnectUnverifiedInbound(reason string, cooldown time.Duration) {
	if admission := sp.server.inboundAdmission; admission != nil {
		admission.CoolDown(sp.inboundRemoteAddr, cooldown)
	}
	sp.server.spamcoinersKicked.Add(1)
	srvrLog.Infof("Disconnecting inbound peer %v: %s", sp, reason)
	sp.Disconnect()
}

// forkProbeResult recognizes replies anchored in shared history. Only a
// contiguous response reaching the fork checkpoint establishes chain identity.
func forkProbeResult(headers []*wire.BlockHeader) (anchored, complete, matches bool) {
	if len(headers) == 0 || headers[0].PrevBlock != *xbtForkAnchor {
		return false, false, false
	}
	if len(headers) < xbtForkProbeLength {
		return true, false, false
	}
	previous := *xbtForkAnchor
	for _, header := range headers[:xbtForkProbeLength] {
		if header.PrevBlock != previous {
			return true, false, false
		}
		previous = header.BlockHash()
	}
	return true, true, previous == *xbtForkCheckpoint
}

func (sp *serverPeer) handleInboundForkProbe(msg *wire.MsgHeaders) bool {
	if !sp.forkProbePending.Load() {
		return false
	}
	anchored, complete, matches := forkProbeResult(msg.Headers)
	if complete && sp.forkProbePending.Swap(false) {
		if matches {
			sp.forkVerified.Store(true)
			sp.server.inboundProofs.Add(1)
			srvrLog.Infof("Verified inbound XBT peer %s (id %d)", sp.Addr(), sp.ID())
		} else {
			sp.server.inboundProofConflicts.Add(1)
			sp.disconnectUnverifiedInbound("conflicting XBT mainnet checkpoint", time.Hour)
		}
	}
	return anchored
}
