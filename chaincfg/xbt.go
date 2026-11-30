// Copyright (c) 2026 xbtd contributors. ISC license.
package chaincfg

const XBTMainNetForkHeight = 961640
const XBTMainNetSharedHeight = 961631
const XBTMainNetSharedHash = "00000000000000000000807f9dc917442a67910426d79ebb2f8aa2149327ce8a"
const XBTMainNetForkHash = "0000000000000050c1e5f69672f459293be14f46e5a494e7a8c8541396f18eeb"

// XBT fork schedules are separate from Bitcoin's historical deployments.
// A zero Blake2bHeight leaves a test network unscheduled.
func (p *Params) Blake2bActive(height int32) bool {
	return p.Blake2bHeight > 0 && height >= p.Blake2bHeight
}
func (p *Params) ReducedDataActive(height int32, parentMTP int64) bool {
	return p.Blake2bActive(height) && parentMTP < p.RdtsExpiryTime
}
func init() {
	TestNet4Params.Blake2bHeight = 150308
	TestNet4Params.Blake2bTargetShift = 20
	TestNet4Params.RdtsExpiryTime = 1806537600
	TestNet4Params.CoinbaseMaturityLongStart = 151406
	TestNet4Params.CoinbaseMaturityLongEnforce = 151550
	TestNet4Params.CoinbaseMaturityLongRelease = 154801
	TestNet4Params.CoinbaseMaturityLong = 3395
	// The upstream Bitcoin testnet4 DNS seeds do not advertise XBT.
	TestNet4Params.DNSSeeds = nil

	MainNetParams.Blake2bHeight = XBTMainNetForkHeight
	MainNetParams.Blake2bTargetShift = 22
	MainNetParams.Blake2bHeadline = "8-30 NYPost Deride And Conquer"
	MainNetParams.RdtsExpiryTime = 1819756800
	MainNetParams.CoinbaseMaturityHistoricalStart = 973440
	MainNetParams.CoinbaseMaturityHistoricalRelease = 979920
	MainNetParams.CoinbaseMaturityLongStart = 979919
	MainNetParams.CoinbaseMaturityLongEnforce = 979919
	MainNetParams.CoinbaseMaturityLong = 25920
	MainNetParams.CoinbaseMaturityUntilRDTS = true
	// Only DNS service-bit filtering endpoints that explicitly support XBT.
	MainNetParams.DNSSeeds = []DNSSeed{{Host: "dnsseed.bitcoin.dashjr-list-of-p2p-nodes.us", HasFiltering: true}, {Host: "seed.bitcoin.haf.ovh", HasFiltering: true}, {Host: "seed.thelionpool.org", HasFiltering: true}}
	// Discard every BTC-only checkpoint after the shared history.
	retained := MainNetParams.Checkpoints[:0]
	for _, cp := range MainNetParams.Checkpoints {
		if cp.Height < 961632 {
			retained = append(retained, cp)
		}
	}
	MainNetParams.Checkpoints = retained
	MainNetParams.Checkpoints = append(MainNetParams.Checkpoints, Checkpoint{Height: XBTMainNetForkHeight, Hash: newHashFromStr(XBTMainNetForkHash)})
}
