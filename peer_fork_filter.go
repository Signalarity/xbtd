// Copyright (c) 2026 xbtd contributors. ISC license.

package main

import (
	"fmt"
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

func (sp *serverPeer) probeForkIdentity() *time.Timer {
	if sp.server.chain == nil || sp.server.chainParams == nil ||
		sp.server.chainParams.Net != wire.MainNet ||
		sp.server.chain.BestSnapshot().Height < chaincfg.XBTMainNetForkHeight {
		return nil
	}
	// A peer below the XBT checkpoint cannot return the complete proof yet.
	// Keep it connected and let the ordinary peer lifecycle track its progress;
	// a partial response is not evidence of a competing chain.
	reportedHeight := sp.StatsSnapshot().LastBlock
	if reportedHeight > chaincfg.XBTMainNetSharedHeight &&
		reportedHeight < chaincfg.XBTMainNetForkHeight {
		srvrLog.Infof("Deferring XBT peer proof for %s (id %d, client %q): reported height %d is below checkpoint %d",
			sp.Addr(), sp.ID(), sp.UserAgent(), reportedHeight,
			chaincfg.XBTMainNetForkHeight)
		return nil
	}
	sp.forkProbePending.Store(true)
	stats := sp.StatsSnapshot()
	sp.forkProbeStarted = time.Now()
	sp.forkProbeHeaders = 0
	srvrLog.Infof("XBT peer proof requested from %s (id %d, inbound=%t, client %q, reported height %d): %d headers from shared height %d to checkpoint %d; timeout %s",
		sp.Addr(), sp.ID(), sp.Inbound(), sp.UserAgent(), stats.LastBlock,
		xbtForkProbeLength, chaincfg.XBTMainNetSharedHeight,
		chaincfg.XBTMainNetForkHeight, xbtForkProofTimeout)
	msg := wire.NewMsgGetHeaders()
	msg.BlockLocatorHashes = []*chainhash.Hash{xbtForkAnchor}
	msg.HashStop = *xbtForkCheckpoint
	sp.QueueMessage(msg, nil)
	return time.AfterFunc(xbtForkProofTimeout, func() {
		if sp.forkProbePending.Swap(false) && sp.Connected() {
			if sp.Inbound() {
				sp.server.inboundProofTimeouts.Add(1)
			}
			stats := sp.StatsSnapshot()
			reason := fmt.Sprintf("XBT checkpoint proof timed out after %d header response(s); client %q reported height %d",
				sp.forkProbeHeaders, sp.UserAgent(), stats.LastBlock)
			sp.logInboundProofOutcome(reason)
			// Timeouts do not prove a conflicting chain, so use only a short
			// cooldown to keep non-responsive scanners from immediately
			// reclaiming inbound slots. Conflicting proofs receive a longer
			// cooldown below.
			sp.disconnectUnverifiedPeer(reason, 5*time.Minute)
		}
	})
}

func (sp *serverPeer) disconnectUnverifiedPeer(reason string, cooldown time.Duration) {
	if admission := sp.server.inboundAdmission; sp.Inbound() && admission != nil && cooldown > 0 {
		admission.CoolDown(sp.inboundRemoteAddr, cooldown)
	}
	if sp.Inbound() {
		sp.server.spamcoinersKicked.Add(1)
	}
	srvrLog.Infof("Disconnecting peer %v: %s", sp, reason)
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
	sp.forkProbeHeaders++
	srvrLog.Infof("XBT peer proof response from %s (id %d, inbound=%t, client %q, reported height %d): headers=%d anchored=%t complete=%t elapsed=%s",
		sp.Addr(), sp.ID(), sp.Inbound(), sp.UserAgent(), sp.StatsSnapshot().LastBlock,
		len(msg.Headers), anchored, complete, time.Since(sp.forkProbeStarted).Round(time.Millisecond))
	if complete && sp.forkProbePending.Swap(false) {
		if matches {
			sp.forkVerified.Store(true)
			if sp.Inbound() {
				sp.server.inboundProofs.Add(1)
			}
			srvrLog.Infof("Verified XBT peer %s (id %d, inbound=%t)", sp.Addr(), sp.ID(), sp.Inbound())
		} else {
			if sp.Inbound() {
				sp.server.inboundProofConflicts.Add(1)
			}
			reason := "conflicting XBT mainnet checkpoint"
			sp.logInboundProofOutcome(reason)
			sp.disconnectUnverifiedPeer(reason, time.Hour)
		}
	} else if anchored && !complete {
		sp.logInboundProofOutcome(fmt.Sprintf("partial anchored XBT header proof: received %d of %d headers", len(msg.Headers), xbtForkProbeLength))
	} else if !anchored {
		sp.logInboundProofOutcome(fmt.Sprintf("unanchored XBT header response: received %d headers", len(msg.Headers)))
	}
	return anchored
}

func (sp *serverPeer) logInboundProofOutcome(outcome string) {
	srvrLog.Infof("XBT inbound proof outcome for %s (id %d, client %q, reported height %d): %s after %s",
		sp.Addr(), sp.ID(), sp.UserAgent(), sp.StatsSnapshot().LastBlock,
		outcome, time.Since(sp.forkProbeStarted).Round(time.Millisecond))
}
