// Copyright (c) 2026 xbtd contributors. ISC license.

package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/Signalarity/xbtd/btcjson"
)

const shrikeWatchWallet = "cormorant"

var historyHTTPClient = &http.Client{
	Transport: &http.Transport{DisableKeepAlives: true},
	Timeout:   25 * time.Second,
	CheckRedirect: func(*http.Request, []*http.Request) error {
		return errors.New("local wallet history RPC redirect refused")
	},
}

// bridgeShrikeHistory serves the existing Knots watch cache on this one named
// wallet. Chain validation, relay, and mempool queries still use xbtd.
func bridgeShrikeHistory(cookiePath string, request *btcjson.Request) (any, error, bool) {
	switch request.Method {
	case "importdescriptors":
		return nil, walletError(-4, "this wallet uses read-only history from the local Knots watch wallet"), true
	case "listdescriptors":
		var includePrivate bool
		if len(request.Params) > 0 && (!walletParam(request.Params, 0, &includePrivate) || includePrivate) {
			return nil, walletError(-8, "only public descriptor listing is available"), true
		}
	case "listsinceblock", "gettransaction", "getwalletinfo":
	default:
		return nil, nil, false
	}

	cookie, err := os.ReadFile(cookiePath)
	if err != nil {
		return nil, walletError(-4, "local Knots wallet history cookie is unavailable"), true
	}
	user, pass, ok := strings.Cut(strings.TrimSpace(string(cookie)), ":")
	if !ok || user == "" || pass == "" {
		return nil, walletError(-4, "local Knots wallet history cookie is invalid"), true
	}
	payload, err := json.Marshal(map[string]any{"jsonrpc": "1.0", "id": "xbtd-history", "method": request.Method, "params": request.Params})
	if err != nil {
		return nil, walletError(-4, "could not encode local wallet history request"), true
	}
	ctx, cancel := context.WithTimeout(context.Background(), 25*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, "POST", "http://127.0.0.1:8332/wallet/"+shrikeWatchWallet, bytes.NewReader(payload))
	if err != nil {
		return nil, walletError(-4, "could not create local wallet history request"), true
	}
	req.SetBasicAuth(user, pass)
	req.Header.Set("Content-Type", "application/json")
	response, err := historyHTTPClient.Do(req)
	if err != nil {
		return nil, walletError(-4, "local Knots wallet history RPC is unavailable"), true
	}
	defer response.Body.Close()
	var message struct {
		Result json.RawMessage   `json:"result"`
		Error  *btcjson.RPCError `json:"error"`
	}
	if err := json.NewDecoder(io.LimitReader(response.Body, 32<<20)).Decode(&message); err != nil {
		return nil, walletError(-4, "local Knots wallet history RPC returned an invalid response"), true
	}
	if message.Error != nil {
		return nil, message.Error, true
	}
	if response.StatusCode != http.StatusOK || len(message.Result) == 0 {
		return nil, walletError(-4, "local Knots wallet history RPC did not return data"), true
	}
	return message.Result, nil, true
}
