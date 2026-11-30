// Copyright (c) 2026 xbtd contributors. ISC license.

package main

import (
	"slices"
	"testing"

	"github.com/btcsuite/btcd/chaincfg/v2"
)

func TestWalletDescriptorVectors(t *testing.T) {
	sum, err := walletDescriptorChecksum("raw(deadbeef)")
	if err != nil || sum != "89f8spxm" {
		t.Fatalf("BIP380 checksum = %q, %v", sum, err)
	}
	const descriptor = "wpkh(xpub6CatWdiZiodmUeTDp8LT5or8nmbKNcuyvz7WyksVFkKB4RHwCD3XyuvPEbvqAQY3rAPshWcMLoP2fMFMKHPJ4ZeZXYVUhLv1VMrjPC7PW6V/0/*)#kj7aqcx6"
	want := []string{
		"bc1qcr8te4kr609gcawutmrza0j4xv80jy8z306fyu",
		"bc1qnjg0jd8228aq7egyzacy8cys3knf9xvrerkf9g",
		"bc1qp59yckz4ae5c4efgw2s5wfyvrz0ala7rgvuz8z",
	}
	_, scripts, addresses, err := descriptorScripts(descriptor, 0, 2, &chaincfg.MainNetParams)
	if err != nil || !slices.Equal(addresses, want) || len(scripts) != len(want) {
		t.Fatalf("BIP84 addresses = %v, %v", addresses, err)
	}
	if _, _, _, err := descriptorScripts(descriptor, 0, 2, &chaincfg.RegressionNetParams); err == nil {
		t.Fatal("accepted mainnet descriptor on regtest")
	}
	if _, _, _, err := descriptorScripts(descriptor[:len(descriptor)-1]+"a", 0, 2, &chaincfg.MainNetParams); err == nil {
		t.Fatal("accepted malformed descriptor checksum")
	}
}

func TestWalletImportNormalizesPublicInputs(t *testing.T) {
	const zpub = "zpub6rFR7y4Q2AijBEqTUquhVz398htDFrtymD9xYYfG1m4wAcvPhXNfE3EfH1r1ADqtfSdVCToUG868RvUUkgDKf31mGDtKsAYz2oz2AGutZYs"
	result, err := normalizeWalletImport(zpub, &chaincfg.MainNetParams)
	if err != nil || len(result) != 2 || result[0].Internal || !result[1].Internal || !result[0].Ranged {
		t.Fatalf("account import = %v, %v", result, err)
	}
	want := "bc1qcr8te4kr609gcawutmrza0j4xv80jy8z306fyu"
	_, _, addresses, err := descriptorScripts(result[0].Descriptor, 0, 0, &chaincfg.MainNetParams)
	if err != nil || len(addresses) != 1 || addresses[0] != want {
		t.Fatalf("account receive address = %v, %v", addresses, err)
	}
	multipath, err := normalizeWalletImport("wpkh("+zpub+"/<0;1>/*)", &chaincfg.MainNetParams)
	if err != nil || !slices.Equal(result, multipath) {
		t.Fatalf("multipath import = %v, %v", multipath, err)
	}
	single, err := normalizeWalletImport(want, &chaincfg.MainNetParams)
	if err != nil || len(single) != 1 || single[0].Ranged {
		t.Fatalf("address import = %v, %v", single, err)
	}
	if _, err := normalizeWalletImport(want+"#wrong", &chaincfg.MainNetParams); err == nil {
		t.Fatal("accepted invalid checksum")
	}
	if _, err := normalizeWalletImport(zpub, &chaincfg.RegressionNetParams); err == nil {
		t.Fatal("accepted a mainnet zpub on regtest")
	}
}
