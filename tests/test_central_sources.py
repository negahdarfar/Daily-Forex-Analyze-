import os
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch
from src.data import central_sources, market_data


class CentralSourceTests(unittest.TestCase):
    def setUp(self):
        central_sources._cache.update({"key": None, "expires": 0, "sources": []})
        self.env = patch.dict(os.environ, {
            "KOROUSH_CENTRAL_BASE_URL": "https://central.example.org",
            "KOROUSH_CENTRAL_TENANT_KEY": "kor_test_key",
            "GITHUB_REPOSITORY": "negahdarfar/daily-forex-analyze-",
        }, clear=False)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        central_sources._cache.update({"key": None, "expires": 0, "sources": []})

    def test_registry_filters_inactive_and_wrong_protocol(self):
        good = {"kind": "data_source", "status": "active", "protocol": "koroush-market-data-v1",
            "capabilities": ["market.ohlc.v1"], "domains": ["forex"],
            "endpoint": "https://prices.example.org/ohlc", "extension_id": "feed.good",
            "version": "1.0.0", "name": "Good", "pricing": {"cost_usd": 0, "zero_cost_attested_by_admin": True, "source_reviewed_by_admin": True, "terms_url": "https://prices.example.org/terms"}}
        off = dict(good, status="disabled", extension_id="feed.off")
        bad = dict(good, protocol="other", extension_id="feed.bad")
        unknown_cost = dict(good, extension_id="feed.unknown", pricing={"status": "unverified"})
        response = Mock()
        response.json.return_value = {"extensions": [good, off, bad, unknown_cost]}
        response.raise_for_status.return_value = None
        with patch.object(central_sources, "_safe_endpoint", return_value=True), patch.object(central_sources.requests, "get", return_value=response):
            result = central_sources.discover_sources(force_refresh=True)
        self.assertEqual([x["extension_id"] for x in result], ["feed.good"])

    def test_ohlc_contract_rejects_future_and_invalid_bars(self):
        payload = {"symbol": "EURUSD", "interval": "1h", "candles": [
            {"open_time": "2026-11-25T01:00:00Z", "close_time": "2026-11-25T02:00:00Z",
             "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.15},
            {"open_time": "2999-01-01T00:00:00Z", "close_time": "2999-01-01T01:00:00Z",
             "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.15},
            {"open_time": "2026-11-25T02:00:00Z", "close_time": "2026-11-25T03:00:00Z",
             "open": 1.1, "high": 1.0, "low": 0.9, "close": 1.15}]}
        result = central_sources._validate_candles(payload, "EURUSD", "1h")
        self.assertIsNotNone(result)
        self.assertEqual(len(result[0]), 1)

    def test_wrong_symbol_is_rejected(self):
        self.assertIsNone(central_sources._validate_candles(
            {"symbol": "GBPUSD", "interval": "1h", "candles": []}, "EURUSD", "1h"))

    def test_registry_is_disabled_without_credentials(self):
        with patch.dict(os.environ, {"KOROUSH_CENTRAL_TENANT_KEY": "", "GITHUB_REPOSITORY": ""}):
            self.assertEqual(central_sources.discover_sources(force_refresh=True), [])

    def test_market_data_selects_freshest_valid_central_candidate(self):
        yahoo = {"symbol": "EURUSD", "status": "available", "provider": "Yahoo Finance",
                 "market_timestamp": "2026-11-25T02:00:00+00:00", "history": object()}
        central = {"symbol": "EURUSD", "status": "available", "provider": "Central FX",
                   "market_timestamp": "2026-11-25T03:00:00+00:00", "history": object(),
                   "sources_checked": ["provider.fx-public-feed"]}
        with patch.object(market_data, "fetch_history", return_value=yahoo), \
             patch.object(market_data, "_exclude_unfinished_daily_bar", return_value=yahoo), \
             patch.object(market_data, "fetch_central_market_history", return_value=central):
            result = market_data.fetch_asset_history(
                {"symbol": "EURUSD", "yahoo": "EURUSD", "category": "forex"}, interval="1h")
        self.assertEqual(result["provider"], "Central FX")

    def test_local_provider_remains_fallback_when_central_is_unavailable(self):
        yahoo = {"symbol": "EURUSD", "status": "available", "provider": "Yahoo Finance",
                 "market_timestamp": "2026-11-25T02:00:00+00:00", "history": object()}
        central = {"symbol": "EURUSD", "status": "unavailable",
                   "sources_checked": ["provider.fx-public-feed"]}
        with patch.object(market_data, "fetch_history", return_value=yahoo), \
             patch.object(market_data, "_exclude_unfinished_daily_bar", return_value=yahoo), \
             patch.object(market_data, "fetch_central_market_history", return_value=central):
            result = market_data.fetch_asset_history(
                {"symbol": "EURUSD", "yahoo": "EURUSD", "category": "forex"}, interval="1h")
        self.assertEqual(result["provider"], "Yahoo Finance")


    def test_registry_rejects_boolean_cost_and_untrusted_terms_url(self):
        good = {"kind": "data_source", "status": "active", "protocol": "koroush-market-data-v1",
            "capabilities": ["market.ohlc.v1"], "domains": ["forex"],
            "endpoint": "https://prices.example.org/ohlc", "extension_id": "feed.good",
            "version": "1.0.0", "name": "Good",
            "pricing": {"cost_usd": 0, "zero_cost_attested_by_admin": True,
                        "source_reviewed_by_admin": True, "terms_url": "https://prices.example.org/terms"}}
        boolean_cost = dict(good, extension_id="feed.boolean-cost",
                            pricing={**good["pricing"], "cost_usd": False})
        invalid_terms = dict(good, extension_id="feed.bad-terms",
                             pricing={**good["pricing"], "terms_url": "javascript:alert(1)"})
        malformed_contract = dict(good, extension_id="feed.bad-contract", capabilities="market.ohlc.v1")
        response = Mock()
        response.json.return_value = {"extensions": [good, boolean_cost, invalid_terms, malformed_contract]}
        response.raise_for_status.return_value = None
        with patch.object(central_sources, "_safe_endpoint", return_value=True), patch.object(central_sources.requests, "get", return_value=response):
            result = central_sources.discover_sources(force_refresh=True)
        self.assertEqual([item["extension_id"] for item in result], ["feed.good"])

    def test_ohlc_contract_rejects_non_finite_values_and_oversized_payload(self):
        invalid = {"symbol": "EURUSD", "interval": "1h", "candles": [
            {"open_time": "2026-11-25T01:00:00Z", "close_time": "2026-11-25T02:00:00Z",
             "open": 1.1, "high": float("inf"), "low": 1.0, "close": 1.15}]}
        self.assertIsNone(central_sources._validate_candles(invalid, "EURUSD", "1h"))
        oversized = {"symbol": "EURUSD", "interval": "1h", "candles": [{}] * 1001}
        self.assertIsNone(central_sources._validate_candles(oversized, "EURUSD", "1h"))


    def test_malformed_central_base_url_fails_closed_without_network_call(self):
        with patch.dict(os.environ, {"KOROUSH_CENTRAL_BASE_URL": "https://central.example.org:invalid"}), \
             patch.object(central_sources.requests, "get") as request:
            self.assertEqual(central_sources.discover_sources(force_refresh=True), [])
            request.assert_not_called()



class MCPMarketDataTests(unittest.TestCase):
    def test_mcp_structured_content_data_wrapper_is_unwrapped(self):
        from types import SimpleNamespace
        from src.data.mcp_sources import _decode_tool_result
        payload = [["ts", "open", "high", "low", "close", "volume", "v", "q", "1"]]
        self.assertEqual(
            _decode_tool_result(SimpleNamespace(structuredContent={"data": payload})),
            payload,
        )
        self.assertEqual(
            _decode_tool_result(SimpleNamespace(
                content=[SimpleNamespace(text='{"data": [["row"]]}')]
            )),
            [["row"]],
        )

    def test_mcp_candle_limit_stays_below_text_response_cap(self):
        from src.data.mcp_sources import _bounded_candle_limit
        self.assertEqual(_bounded_candle_limit(300), 100)
        self.assertEqual(_bounded_candle_limit(50), 50)
        self.assertEqual(_bounded_candle_limit(0), 2)

    def test_mcp_truncated_text_response_is_reported_without_echoing_market_data(self):
        from types import SimpleNamespace
        from src.data.mcp_sources import _decode_tool_result
        result = SimpleNamespace(content=[SimpleNamespace(
            text='[ ["row data"] ] …[truncated 1000 characters]'
        )])
        with self.assertRaisesRegex(ValueError, "truncated the tool result"):
            _decode_tool_result(result)

    def test_mcp_non_json_error_content_is_preserved_in_bounded_exception(self):
        from types import SimpleNamespace
        from src.data.mcp_sources import _decode_tool_result
        result = SimpleNamespace(content=[SimpleNamespace(text="Error: HTTP 403 region blocked")])
        with self.assertRaisesRegex(ValueError, "HTTP 403 region blocked"):
            _decode_tool_result(result)

    def test_exception_group_unwraps_nested_mcp_transport_error(self):
        from src.data.mcp_sources import _exception_detail
        error = ExceptionGroup(
            "TaskGroup",
            [ExceptionGroup("nested", [ConnectionError("transport closed")])],
        )
        self.assertEqual(_exception_detail(error), "ConnectionError: transport closed")

    def test_okx_mcp_parser_keeps_only_confirmed_valid_candles(self):
        from src.data.mcp_sources import normalize_okx_candles
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        payload = [
            [str(now_ms - 3_600_000), "100", "110", "95", "105", "12", "12", "1200", "1"],
            [str(now_ms - 1_800_000), "100", "90", "95", "105", "12", "12", "1200", "1"],
            [str(now_ms - 900_000), "100", "110", "95", "105", "12", "12", "1200", "0"],
        ]
        result = normalize_okx_candles(payload, "BTCUSDT", "1h")
        self.assertIsNotNone(result)
        self.assertEqual(result["provider"], "OKX via fin-data-mcp")
        self.assertEqual(len(result["history"]), 1)
        self.assertEqual(float(result["history"]["Close"].iloc[-1]), 105.0)

    def test_mcp_crypto_source_is_opt_in_and_does_not_start_without_node(self):
        from src.data import mcp_sources
        with patch.dict(os.environ, {"KOROUSH_FIN_DATA_MCP_ENABLED": "false"}), \
             patch.object(mcp_sources.shutil, "which", return_value="/usr/bin/npx"), \
             patch.object(mcp_sources, "_call_crypto_candles") as call:
            self.assertIsNone(mcp_sources.fetch_mcp_crypto_history("BTCUSDT", "1d"))
            call.assert_not_called()

    def test_mcp_server_prefers_pinned_local_entrypoint(self):
        from src.data import mcp_sources
        with patch.dict(os.environ, {"KOROUSH_FIN_DATA_MCP_ENTRYPOINT": "/tmp/fin-data-mcp/dist/index.js"}):
            self.assertEqual(
                mcp_sources._mcp_server_command(),
                ("node", ["/tmp/fin-data-mcp/dist/index.js"]),
            )

    def test_mcp_server_fallback_uses_upstream_documented_npx_command(self):
        from src.data import mcp_sources
        with patch.dict(os.environ, {"KOROUSH_FIN_DATA_MCP_ENTRYPOINT": ""}):
            self.assertEqual(
                mcp_sources._mcp_server_command(),
                ("npx", ["--yes", "github:CohenD/fin-data-mcp"]),
            )

    def test_mcp_crypto_symbol_normalization_and_interval_allowlist(self):
        from src.data import mcp_sources
        with patch.dict(os.environ, {"KOROUSH_FIN_DATA_MCP_ENABLED": "true"}), \
             patch.object(mcp_sources.shutil, "which", return_value=None):
            self.assertIsNone(mcp_sources.fetch_mcp_crypto_history("BTCUSDT", "1d"))
            self.assertIsNone(mcp_sources.fetch_mcp_crypto_history("EURUSD", "1d"))


    def test_usdt_proxy_is_cross_check_only_for_usd_quoted_crypto(self):
        yahoo = {"symbol": "BTCUSD", "status": "available", "provider": "Yahoo Finance",
                 "market_timestamp": "2026-11-25T02:00:00+00:00", "close": 100000.0,
                 "history": object()}
        proxy = {"symbol": "BTCUSD", "status": "available", "provider": "OKX via fin-data-mcp",
                 "market_timestamp": "2026-11-25T03:00:00+00:00", "close": 100050.0,
                 "history": object(), "quote_currency_proxy": True, "market_quote_currency": "USDT"}
        unavailable = {"symbol": "BTCUSD", "status": "unavailable"}
        with patch.object(market_data, "fetch_history", return_value=yahoo), \
             patch.object(market_data, "_exclude_unfinished_daily_bar", return_value=yahoo), \
             patch.object(market_data, "fetch_central_market_history", return_value=None), \
             patch.object(market_data, "fetch_mcp_crypto_history", return_value=proxy), \
             patch.object(market_data, "fetch_binance_history", return_value=unavailable):
            result = market_data.fetch_asset_history(
                {"symbol": "BTCUSD", "yahoo": "BTC-USD", "category": "crypto"}, interval="1h")
        self.assertEqual(result["provider"], "Yahoo Finance")
        self.assertEqual(result["close"], 100000.0)
        self.assertEqual(result["mcp_quote_proxy_crosscheck"]["market_quote_currency"], "USDT")
        self.assertAlmostEqual(result["mcp_quote_proxy_crosscheck"]["difference_pct_vs_yahoo_usd"], 0.05, places=4)


if __name__ == "__main__":
    unittest.main()
