// Copyright (c) 2026 xbtd contributors. ISC license.
// Algorithm ported from Bitcoin Knots script/script.cpp at
// b4c8f9f4aa5715c98d0d550fc1395c2cc7a416f1, Copyright Bitcoin Core and
// Bitcoin Knots developers, MIT license (see ../docs/compatibility/KNOTS-LICENSE).
package txscript

// UnprovenPubkeyBytes implements Knots' static and post-verification pubkey
// accounting. nil verified selects the static estimate; an empty non-nil map
// means no signature actually verified. This is policy, never consensus.
func UnprovenPubkeyBytes(script []byte, witness [][]byte, verified map[string]struct{}) int {
	type token struct {
		op   byte
		data []byte
	}
	var tokens []token
	tokenizer := MakeScriptTokenizer(0, script)
	for tokenizer.Next() {
		tokens = append(tokens, token{tokenizer.Opcode(), tokenizer.Data()})
	}
	if tokenizer.Err() != nil {
		return 0
	}
	count := func(op byte, data []byte, maxCount int) int {
		if op >= OP_1 && op <= OP_16 {
			return int(op-OP_1) + 1
		}
		if (op != 1 && op != 2) || len(data) != int(op) || data[len(data)-1]&0x80 != 0 {
			return -1
		}
		if data[len(data)-1] == 0 && (len(data) == 1 || data[0]&0x80 == 0) {
			return -1
		}
		n := int(data[0])
		if len(data) == 2 {
			n |= int(data[1]) << 8
		}
		if n <= 16 || n > maxCount {
			return -1
		}
		return n
	}
	isPush := func(op byte) bool { return op <= OP_16 && op != OP_RESERVED }
	isNop := func(op byte) bool { return op == OP_NOP || op >= OP_NOP1 && op <= OP_NOP10 }
	digest := func(op byte) int {
		switch op {
		case OP_RIPEMD160, OP_SHA1, OP_HASH160:
			return 20
		case OP_SHA256, OP_HASH256:
			return 32
		}
		return 0
	}
	oddRun := func(run, last int, isDigest bool, next byte) int {
		if (next == OP_EQUAL || next == OP_EQUALVERIFY) && isDigest {
			return run - last
		}
		if next == OP_DROP || next == OP_2DROP {
			return 0
		}
		return run
	}
	hasMultisig := false
	envelope := 0
	last := byte(OP_INVALIDOPCODE)
	for _, t := range tokens {
		if envelope > 0 {
			if t.op == OP_IF || t.op == OP_NOTIF {
				envelope++
			} else if t.op == OP_ENDIF {
				envelope--
			}
		} else if t.op == OP_IF && last == OP_0 {
			envelope = 1
		} else if t.op == OP_CHECKMULTISIG || t.op == OP_CHECKMULTISIGVERIFY {
			hasMultisig = true
		}
		last = t.op
	}
	segwitMultisig := hasMultisig && len(witness) > 0
	pubkeys, provable, unverified, runUnverified, runKeys, pushKeys, multiA := 0, 0, 0, 0, 0, 0, 0
	opened, lastCount, lastACount := -1, -1, -1
	inside := 0
	lastPush, lastKey, lastXOnly, lastVerified := false, false, false, false
	lastKeySize := 0
	lastOp := byte(OP_INVALIDOPCODE)
	odd, oddBytes, oddLast, shortBytes := 0, 0, 0, 0
	oddDigest, shortCarried := false, false
	for _, t := range tokens {
		op, data := t.op, t.data
		enveloped := inside != 0
		pub := op <= OP_PUSHDATA4 && (len(data) == 33 || len(data) == 65) && !(segwitMultisig && len(data) == 65)
		xonly := op <= OP_PUSHDATA4 && len(data) == 32
		c, a := count(op, data, 20), count(op, data, 999)
		_, proved := verified[string(data)]
		proved = proved && (pub || xonly)
		key := false
		switch {
		case inside > 0:
			if op == OP_IF || op == OP_NOTIF {
				inside++
			} else if op == OP_ENDIF {
				inside--
			}
		case op == OP_IF && lastOp == OP_0:
			inside = 1
		case pub:
			if runKeys == 0 {
				opened = lastCount
			}
			runKeys++
			pushKeys++
			pubkeys++
			if !proved {
				runUnverified += len(data)
				unverified += len(data)
			}
			key = true
		case xonly:
			runKeys = 0
			key = true
		case (op == OP_DROP || op == OP_2DROP) && lastPush:
			pubkeys -= pushKeys
			unverified -= runUnverified
			runKeys = 0
			multiA = 0
		case op == OP_CHECKSIG || op == OP_CHECKSIGVERIFY:
			if lastXOnly {
				pubkeys++
				if !lastVerified {
					unverified += lastKeySize
				}
			}
			provable++
			runKeys = 0
			multiA = 0
			if lastKey && op == OP_CHECKSIG {
				multiA = 1
			}
		case op == OP_CHECKSIGADD:
			if lastXOnly {
				pubkeys++
				if !lastVerified {
					unverified += lastKeySize
				}
			}
			if multiA > 0 && lastKey {
				multiA++
			} else {
				multiA = 0
			}
			runKeys = 0
		case (op == OP_NUMEQUAL || op == OP_NUMEQUALVERIFY) && multiA > 0:
			if lastACount > 0 && lastACount <= multiA {
				provable += lastACount - 1
			}
			multiA = 0
			runKeys = 0
		case op == OP_CHECKMULTISIG || op == OP_CHECKMULTISIGVERIFY:
			if opened > 0 && lastCount > 0 && lastCount == runKeys {
				provable += opened
			}
			runKeys = 0
			multiA = 0
		case c < 0:
			runKeys = 0
			if a < 0 {
				multiA = 0
			}
		}
		push := isPush(op)
		if !push {
			pushKeys = 0
			runUnverified = 0
		}
		if hasMultisig && !enveloped {
			if push {
				if shortCarried {
					odd += shortBytes
				} else {
					oddBytes += shortBytes
				}
				shortBytes = 0
				if op <= OP_PUSHDATA4 && len(data) <= 5 && c < 0 {
					shortBytes = len(data)
				}
				shortCarried = false
				oddLast = 0
				if op <= OP_PUSHDATA4 && len(data) > 5 && len(data) != 33 && (segwitMultisig || len(data) != 65) {
					oddLast = len(data)
				}
				oddDigest = oddLast > 0 && digest(lastOp) == len(data)
				oddBytes += oddLast
			} else {
				odd += oddRun(oddBytes, oddLast, oddDigest, op)
				oddBytes = 0
				oddLast = 0
				oddDigest = false
				if op == OP_CODESEPARATOR || (isNop(op) && op != OP_CHECKLOCKTIMEVERIFY && op != OP_CHECKSEQUENCEVERIFY) {
					shortCarried = true
				} else {
					shortBytes = 0
				}
			}
		}
		if !isNop(op) {
			lastKey = key
			lastXOnly = xonly && inside == 0
			lastVerified = proved
			lastKeySize = len(data)
		}
		lastOp = op
		lastCount = c
		lastACount = a
		lastPush = push
	}
	if len(witness) > 0 {
		signatures := 0
		for i := 0; i+1 < len(witness); i++ {
			if len(witness[i]) >= 64 && len(witness[i]) <= 73 {
				signatures++
			}
		}
		provable = min(provable, signatures)
	}
	if hasMultisig {
		odd += oddRun(oddBytes, oddLast, oddDigest, OP_INVALIDOPCODE)
	}
	static := max(0, pubkeys-provable-10)*33 + odd
	if verified == nil {
		return static
	}
	return max(static, max(0, unverified-330)+odd)
}
