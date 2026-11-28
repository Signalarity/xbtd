// Copyright (c) 2026 xbtd contributors. ISC license.
package txscript

// EnableKeyRecording requests a policy-only record of exact serialized public
// keys that passed real signature verification in this input. It does not change
// execution or consensus. Call before Execute, on the engine's owning goroutine.
func (vm *Engine) EnableKeyRecording() { vm.verifiedKeys = make(map[string]struct{}) }
func (vm *Engine) recordVerifiedKey(key []byte) {
	if vm.verifiedKeys != nil {
		vm.verifiedKeys[string(key)] = struct{}{}
	}
}

// VerifiedKeys returns an independent copy. Empty signatures, failed checks,
// skipped branches and unknown future key types earn no credit. Cache hits for
// an identical signature/hash/key are real verification and earn the same credit.
func (vm *Engine) VerifiedKeys() map[string]struct{} {
	keys := make(map[string]struct{}, len(vm.verifiedKeys))
	for k := range vm.verifiedKeys {
		keys[k] = struct{}{}
	}
	return keys
}
