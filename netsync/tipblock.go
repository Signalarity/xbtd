package netsync

import (
	"time"

	peerpkg "github.com/Signalarity/xbtd/peer"
	"github.com/btcsuite/btcd/chainhash/v2"
	"github.com/btcsuite/btcd/wire/v2"
)

const (
	tipBlockRetryDelay = 3 * time.Second
	maxTipRequests     = 64
)

// tipBlockRequest tracks the original request and at most one retry. Both
// peers may still reply, even after one of their blocks has been accepted.
type tipBlockRequest struct {
	primary   *peerpkg.Peer
	alternate *peerpkg.Peer
	retry     *peerpkg.Peer
	requested time.Time
	retried   bool
	accepted  bool
}

func (r *tipBlockRequest) hasPeer(peer *peerpkg.Peer) bool {
	return r != nil && (r.primary == peer || r.retry == peer)
}

func (sm *SyncManager) dropTipBlockRequests(peer *peerpkg.Peer) {
	for hash, request := range sm.tipBlockRequests {
		if request.hasPeer(peer) {
			sm.finishTipBlockRequest(hash, peer, false)
		}
	}
}

func (sm *SyncManager) trackTipBlockRequest(hash chainhash.Hash, peer *peerpkg.Peer) {
	if sm.ibdMode || len(sm.tipBlockRequests) >= maxTipRequests || sm.tipBlockRequests[hash] != nil {
		return
	}
	sm.tipBlockRequests[hash] = &tipBlockRequest{primary: peer, requested: time.Now()}
}

func (sm *SyncManager) noteTipBlockAlternate(hash chainhash.Hash, peer *peerpkg.Peer) {
	request := sm.tipBlockRequests[hash]
	if request == nil || request.primary == peer || request.retried {
		return
	}
	if !sm.peerAvailable(request.alternate) {
		request.alternate = peer
	}
}

func (sm *SyncManager) retryTipBlockRequests(now time.Time) {
	for hash, request := range sm.tipBlockRequests {
		if now.Sub(request.requested) >= tipBlockRetryDelay {
			sm.retryTipBlockRequest(hash, request)
		}
	}
}

func (sm *SyncManager) retryTipBlockRequest(hash chainhash.Hash, request *tipBlockRequest) {
	alternate := request.alternate
	if sm.ibdMode || request.retried || request.accepted ||
		!sm.peerAvailable(alternate) {
		return
	}
	state := sm.peerStates[alternate]
	if state == nil || len(state.requestedBlocks) >= maxRequestedBlocks {
		return
	}

	msg := wire.NewMsgGetDataSizeHint(1)
	invType := wire.InvTypeBlock
	if alternate.IsWitnessEnabled() {
		invType = wire.InvTypeWitnessBlock
	}
	_ = msg.AddInvVect(wire.NewInvVect(invType, &hash))
	state.requestedBlocks[hash] = struct{}{}
	sm.requestedBlocks[hash] = inFlightRequest{
		peer: alternate, requestedAt: time.Now(),
	}
	request.retry = alternate
	request.retried = true
	log.Debugf("Retrying tip block %v with %s", hash, alternate)
	alternate.QueueMessage(msg, nil)
}

func (sm *SyncManager) finishTipBlockRequest(hash chainhash.Hash, peer *peerpkg.Peer, accepted bool) {
	request := sm.tipBlockRequests[hash]
	if state := sm.peerStates[peer]; state != nil {
		delete(state.requestedBlocks, hash)
	}
	request.accepted = request.accepted || accepted
	if peer == request.primary {
		request.primary = nil
		// A disconnect or notfound can make the original request fail
		// before the retry timer fires.
		sm.retryTipBlockRequest(hash, request)
	}
	if peer == request.retry {
		request.retry = nil
	}
	if request.primary == nil && request.retry == nil {
		delete(sm.tipBlockRequests, hash)
		delete(sm.requestedBlocks, hash)
	}
}
