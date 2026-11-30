// Copyright (c) 2026 xbtd contributors. ISC license.
// Policy based on Plumb 6, Copyright Bitcoin Core and Bitcoin Knots developers,
// MIT license (see ../docs/compatibility/KNOTS-LICENSE).

package mempool

import (
	"bytes"
	"encoding/json"

	"github.com/btcsuite/btcd/btcec/v2/schnorr"
	"github.com/btcsuite/btcd/txscript/v2"
	"github.com/btcsuite/btcd/wire/v2"
)

// PlumbPolicy applies optional data-carrier filters at mempool admission.
type PlumbPolicy struct {
	RejectFakeOutputs   bool
	RejectDeadBranches  bool
	RejectBareEnvelopes bool
	PermitFakeMultisig  bool
	RejectTokenMessages bool
}

func jsonTokenMessage(data []byte) bool {
	decoder := json.NewDecoder(bytes.NewReader(bytes.TrimPrefix(data, []byte{0xef, 0xbb, 0xbf})))
	token, err := decoder.Token()
	if err != nil || token != json.Delim('{') {
		return false
	}
	for decoder.More() {
		key, err := decoder.Token()
		if err != nil {
			return false
		}
		if key == "p" {
			value, err := decoder.Token()
			if err != nil {
				return false
			}
			if _, ok := value.(string); ok {
				return true
			}
			// Token consumes only the opener of a compound value. Skip
			// that value before looking for any later protocol key.
			if delim, ok := value.(json.Delim); ok && (delim == '{' || delim == '[') {
				depth := 1
				for depth > 0 {
					part, err := decoder.Token()
					if err != nil {
						return false
					}
					switch part {
					case json.Delim('{'), json.Delim('['):
						depth++
					case json.Delim('}'), json.Delim(']'):
						depth--
					}
				}
			}
			continue
		}
		var ignored json.RawMessage
		if decoder.Decode(&ignored) != nil {
			return false
		}
	}
	return false
}

func tokenMessageReason(script []byte) string {
	t := txscript.MakeScriptTokenizer(0, script)
	if !t.Next() || t.Opcode() != txscript.OP_RETURN {
		return ""
	}
	var first, joined []byte
	seen := false
	for t.Next() {
		if t.Opcode() <= txscript.OP_PUSHDATA4 {
			if !seen {
				first = t.Data()
				seen = true
			}
			joined = append(joined, t.Data()...)
		}
	}
	if t.Err() != nil {
		return ""
	}
	if jsonTokenMessage(first) || jsonTokenMessage(joined) {
		return "tokens-json"
	}
	if bytes.HasPrefix(first, []byte("omni")) && len(joined) >= 8 && joined[4] == 0 {
		return "tokens-omni"
	}
	return ""
}

func outputProgram(script []byte, class txscript.ScriptClass) []byte {
	switch class {
	case txscript.PubKeyHashTy:
		return script[3:23]
	case txscript.ScriptHashTy:
		return script[2:22]
	case txscript.WitnessV0PubKeyHashTy, txscript.WitnessV0ScriptHashTy, txscript.WitnessV1TaprootTy:
		return script[2:]
	}
	return nil
}

func programLooksLikeData(program []byte) bool {
	if bytes.Equal(program, make([]byte, len(program))) {
		return false
	}
	var counts [256]uint8
	run := 0
	var previous byte
	for _, b := range program {
		counts[b]++
		if run > 0 && b == previous {
			run++
		} else {
			run = 1
		}
		if counts[b] >= 8 || run >= 6 {
			return true
		}
		previous = b
	}
	return false
}

func fakeOutputBytes(outputs []*wire.TxOut) int {
	type group struct {
		class txscript.ScriptClass
		value int64
	}
	type candidate struct {
		group group
		size  int
	}
	var candidates []candidate
	marked := make(map[group]bool)
	dustRuns := make(map[group]map[string]struct{})
	curveChecks := 0
	for _, out := range outputs {
		class := txscript.GetScriptClass(out.PkScript)
		program := outputProgram(out.PkScript, class)
		if len(program) == 0 {
			continue
		}
		key := group{class, out.Value}
		data := programLooksLikeData(program)
		if !data && class == txscript.WitnessV1TaprootTy && curveChecks < 64 {
			curveChecks++
			_, err := schnorr.ParsePubKey(program)
			data = err != nil
		}
		if data {
			marked[key] = true
		}
		if class == txscript.WitnessV0ScriptHashTy && out.Value <= 546 {
			if dustRuns[key] == nil {
				dustRuns[key] = make(map[string]struct{})
			}
			dustRuns[key][string(program)] = struct{}{}
		}
		candidates = append(candidates, candidate{key, len(program) + 9})
	}
	total := 0
	for _, output := range candidates {
		if marked[output.group] || len(dustRuns[output.group]) >= 3 {
			total += output.size
		}
	}
	return total
}

type knownTruth uint8

const (
	unknownTruth knownTruth = iota
	falseTruth
	trueTruth
)

func pushTruth(op byte, data []byte) knownTruth {
	if op == txscript.OP_1NEGATE || op >= txscript.OP_1 && op <= txscript.OP_16 {
		return trueTruth
	}
	for i, b := range data {
		if b != 0 && (b != 0x80 || i != len(data)-1) {
			return trueTruth
		}
	}
	return falseTruth
}

// plumbScriptData recognizes push/drop envelopes and branches whose guards are
// provably constant. Unmodeled operations discard inferred stack values.
func plumbScriptData(script []byte, deadBranches, bareEnvelopes bool) int {
	if (!deadBranches && !bareEnvelopes) || len(script) == 0 || script[0] == txscript.OP_RETURN {
		return 0
	}
	type frame struct {
		known   bool
		skipped bool
		start   int
	}
	var frames []frame
	var stack []knownTruth
	pop := func() knownTruth {
		if len(stack) == 0 {
			return unknownTruth
		}
		n := len(stack) - 1
		value := stack[n]
		stack = stack[:n]
		return value
	}
	t := txscript.MakeScriptTokenizer(0, script)
	start, previous, envelopeStart, skipping, counted := 0, 0, -1, 0, 0
	for t.Next() {
		end := int(t.ByteIndex())
		op := t.Opcode()
		push := op <= txscript.OP_PUSHDATA4 || op == txscript.OP_1NEGATE || op >= txscript.OP_1 && op <= txscript.OP_16
		switch op {
		case txscript.OP_IF, txscript.OP_NOTIF:
			if skipping > 0 {
				frames = append(frames, frame{skipped: true, start: -1})
				skipping++
			} else {
				condition := pop()
				known := deadBranches && condition != unknownTruth
				skip := known && (condition == trueTruth) != (op == txscript.OP_IF)
				f := frame{known: known, skipped: skip, start: -1}
				if skip {
					f.start = previous
					skipping++
				}
				frames = append(frames, f)
			}
		case txscript.OP_ELSE, txscript.OP_ENDIF:
			if len(frames) == 0 {
				return 0
			}
			idx := len(frames) - 1
			f := &frames[idx]
			if f.skipped && (skipping == 1 || op == txscript.OP_ENDIF) {
				if f.start >= 0 {
					counted += end - f.start
				}
				skipping--
				f.skipped = false
				f.start = -1
			} else if skipping == 0 && op == txscript.OP_ELSE && f.known {
				f.skipped = true
				f.start = start
				skipping++
			}
			if !f.known && skipping == 0 {
				stack = stack[:0]
			}
			if op == txscript.OP_ENDIF {
				frames = frames[:idx]
			}
		default:
			if skipping == 0 {
				switch {
				case push:
					stack = append(stack, pushTruth(op, t.Data()))
				case op == txscript.OP_DUP:
					if len(stack) > 0 {
						stack = append(stack, stack[len(stack)-1])
					}
				case op == txscript.OP_DROP || op == txscript.OP_2DROP:
					pop()
					if op == txscript.OP_2DROP {
						pop()
					}
					if bareEnvelopes && envelopeStart >= 0 {
						counted += end - envelopeStart
					}
				case op == txscript.OP_NOT || op == txscript.OP_0NOTEQUAL:
					value := pop()
					if op == txscript.OP_NOT && value != unknownTruth {
						value = falseTruth + trueTruth - value
					}
					stack = append(stack, value)
				case op != txscript.OP_NOP:
					stack = stack[:0]
				}
			}
		}
		if !push || skipping > 0 {
			envelopeStart = -1
		} else if envelopeStart < 0 {
			envelopeStart = start
		}
		previous, start = start, end
	}
	if t.Err() != nil || len(frames) != 0 {
		return 0
	}
	return counted
}
