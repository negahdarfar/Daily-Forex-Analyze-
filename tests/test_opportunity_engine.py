import unittest
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from src.analysis.opportunity_engine import resample_completed_4h, completed_hourly_candles, rank_opportunities, build_opportunity, calculate_net_rr, _weighted_score
from src.analysis.laplace_tail import fit_laplace, laplace_upper_tail, estimate_terminal_target_probability
from src.analysis.laplace_validation import non_overlapping_log_returns, evaluate_laplace_walk_forward


class LaplaceTailTests(unittest.TestCase):
    def test_fit_uses_median_and_mean_absolute_deviation(self):
        fitted = fit_laplace([-2, -1, 0, 1, 2], min_samples=5)
        self.assertEqual(fitted["status"], "ok")
        self.assertEqual(fitted["mu"], 0.0)
        self.assertEqual(fitted["b"], 1.2)

    def test_fit_does_not_estimate_with_insufficient_history(self):
        fitted = fit_laplace([0.01, -0.01], min_samples=3)
        self.assertEqual(fitted["status"], "insufficient_history")
        self.assertIsNone(fitted["b"])

    def test_upper_tail_covers_both_sides_of_location(self):
        self.assertAlmostEqual(laplace_upper_tail(1.0, 0.0, 1.0), 0.5 * np.exp(-1.0))
        self.assertAlmostEqual(laplace_upper_tail(-1.0, 0.0, 1.0), 1.0 - 0.5 * np.exp(-1.0))

    def test_terminal_target_probability_supports_bearish_direction(self):
        returns = np.tile(np.array([-0.02, -0.01, 0.0, 0.01, 0.02]), 30)
        result = estimate_terminal_target_probability(
            returns, entry=100.0, target=95.0, direction="bearish", min_samples=100
        )
        self.assertEqual(result["status"], "ok")
        self.assertGreater(result["probability"], 0.0)
        self.assertLess(result["probability"], 1.0)
        self.assertAlmostEqual(result["threshold"], abs(np.log(95.0 / 100.0)))

    def test_terminal_probability_rejects_target_on_wrong_side(self):
        result = estimate_terminal_target_probability(
            [0.01] * 100, entry=100.0, target=105.0, direction="bearish"
        )
        self.assertEqual(result["status"], "target_not_in_trade_direction")
        self.assertIsNone(result["probability"])

    def test_laplace_probability_changes_ranking_score_at_configured_weight(self):
        score, coverage, weights = _weighted_score(
            {"technical": 80.0, "laplace_probability": 100.0},
            {"technical": 100.0},
            laplace_weight_pct=10.0,
        )
        self.assertEqual(score, 82.0)
        self.assertEqual(coverage, ["laplace_probability", "technical"])
        self.assertEqual(weights["laplace_probability"], 0.1)

    def test_unavailable_laplace_output_does_not_change_base_score(self):
        score, _, _ = _weighted_score(
            {"technical": 80.0, "laplace_probability": None},
            {"technical": 100.0},
            laplace_weight_pct=10.0,
        )
        self.assertEqual(score, 80.0)

    def test_historical_four_hour_returns_are_non_overlapping_and_epoch_aligned(self):
        index = pd.date_range("2026-01-01T00:00:00Z", periods=12, freq="h")
        close = pd.Series(np.arange(100.0, 112.0), index=index)
        returns = non_overlapping_log_returns(close, horizon_bars=4)
        self.assertEqual(len(returns), 2)
        self.assertEqual(list(returns.index), [
            pd.Timestamp("2026-01-01T04:00:00Z"),
            pd.Timestamp("2026-01-01T08:00:00Z"),
        ])

    def test_walk_forward_probability_evaluation_uses_prior_history_and_future_close(self):
        index = pd.date_range("2026-01-01T00:00:00Z", periods=300, freq="h")
        increments = 0.0004 * np.sin(np.arange(300) / 5.0) + 0.0001
        close = pd.Series(100.0 * np.exp(np.cumsum(increments)), index=index)
        positions = [120, 140, 160, 180, 200, 220, 240, 260]
        signals = pd.DataFrame({
            "signal_time": [index[pos] for pos in positions],
            "entry": [close.iloc[pos] for pos in positions],
            "target": [close.iloc[pos] * 1.001 for pos in positions],
            "direction": ["bullish"] * len(positions),
        })
        result = evaluate_laplace_walk_forward(
            signals, close, min_history=20, max_history=100, min_forecasts=5
        )
        self.assertEqual(result["status"], "evaluated")
        self.assertEqual(result["forecast_count"], len(positions))
        self.assertIn("brier_score", result["metrics"]["laplace"])
        self.assertIn("brier_score", result["metrics"]["gaussian"])
        self.assertIn("brier_score", result["metrics"]["empirical"])
        self.assertTrue(all(row["history_count"] >= 20 for row in result["forecasts"]))


class MultiTimeframeDataTests(unittest.TestCase):
    def test_resample_excludes_incomplete_hour_and_four_hour_bucket(self):
        index = pd.date_range("2026-11-23T00:00:00Z", periods=12, freq="h")
        close = np.arange(100.0, 112.0)
        frame = pd.DataFrame({
            "Open": close - 0.2, "High": close + 0.5,
            "Low": close - 0.5, "Close": close, "Volume": 10,
        }, index=index)
        result = resample_completed_4h(frame, datetime.fromisoformat("2026-11-23T11:30:00+00:00"))
        self.assertEqual(len(result), 2)
        self.assertEqual(list(result.index), [
            pd.Timestamp("2026-11-23T04:00:00Z"),
            pd.Timestamp("2026-11-23T08:00:00Z"),
        ])
        self.assertEqual(result.iloc[0]["Volume"], 40)

    def test_completed_hourly_filter_drops_current_open_candle(self):
        index = pd.date_range("2026-11-23T07:00:00Z", periods=3, freq="h")
        close = np.array([100.0, 101.0, 102.0])
        frame = pd.DataFrame({
            "Open": close - 0.2, "High": close + 0.5,
            "Low": close - 0.5, "Close": close,
        }, index=index)
        result = completed_hourly_candles(frame, datetime.fromisoformat("2026-11-23T09:30:00+00:00"))
        self.assertEqual(len(result), 2)
        self.assertEqual(result.index[-1], pd.Timestamp("2026-11-23T08:00:00Z"))

    def test_resample_rejects_four_bars_with_missing_hour_and_wrong_bucket(self):
        index = pd.to_datetime([
            "2026-11-23T00:30:00Z", "2026-11-23T01:30:00Z",
            "2026-11-23T02:30:00Z", "2026-11-23T03:30:00Z",
        ])
        close = np.array([100.0, 101.0, 102.0, 103.0])
        frame = pd.DataFrame({
            "Open": close - 0.1, "High": close + 1,
            "Low": close - 1, "Close": close,
        }, index=index)
        result = resample_completed_4h(frame, datetime.fromisoformat("2026-11-23T05:00:00+00:00"))
        self.assertEqual(len(result), 0)

    def test_resample_rejects_missing_hour_even_when_four_rows_exist(self):
        index = pd.to_datetime([
            "2026-11-23T00:00:00Z", "2026-11-23T01:00:00Z",
            "2026-11-23T03:00:00Z", "2026-11-23T04:00:00Z",
        ])
        close = np.array([100.0, 101.0, 103.0, 104.0])
        frame = pd.DataFrame({
            "Open": close - 0.1, "High": close + 1,
            "Low": close - 1, "Close": close,
        }, index=index)
        result = resample_completed_4h(frame, datetime.fromisoformat("2026-11-23T08:00:00+00:00"))
        self.assertEqual(len(result), 0)

    def test_ohlc_inconsistent_candle_is_rejected(self):
        from src.analysis.opportunity_engine import _clean_ohlc
        index = pd.date_range("2026-11-23T00:00:00Z", periods=1, freq="h")
        frame = pd.DataFrame({
            "Open": [105.0], "High": [104.0], "Low": [99.0], "Close": [103.0]
        }, index=index)
        self.assertTrue(_clean_ohlc(frame).empty)

    def test_resample_requires_four_complete_hourly_bars(self):
        index = pd.date_range("2026-11-23T00:00:00Z", periods=12, freq="h")
        close = np.arange(100.0, 112.0)
        frame = pd.DataFrame({
            "Open": close, "High": close + 1, "Low": close - 1,
            "Close": close,
        }, index=index)
        result = resample_completed_4h(frame, datetime.fromisoformat("2026-11-23T12:30:00+00:00"))
        self.assertEqual(len(result), 3)
        self.assertTrue((result.index <= pd.Timestamp("2026-11-23T12:30:00Z")).all())


class NetRiskRewardTests(unittest.TestCase):
    def test_long_net_rr_after_round_trip_cost(self):
        result = calculate_net_rr("bullish", entry=100, stop=95, target=115, round_trip_cost_price=1)
        self.assertEqual(result["gross_rr"], 3.0)
        self.assertAlmostEqual(result["net_rr"], 14 / 6, places=5)

    def test_short_net_rr_after_round_trip_cost(self):
        result = calculate_net_rr("bearish", entry=100, stop=105, target=85, round_trip_cost_price=1)
        self.assertEqual(result["gross_rr"], 3.0)
        self.assertAlmostEqual(result["net_rr"], 14 / 6, places=5)

    def test_missing_or_excessive_cost_never_returns_net_rr(self):
        self.assertIsNone(calculate_net_rr("bullish", 100, 95, 115, None)["net_rr"])
        self.assertIsNone(calculate_net_rr("bullish", 100, 95, 100.5, 1)["net_rr"])
        self.assertIsNone(calculate_net_rr("bearish", 100, 95, 85, 1)["gross_rr"])


class OpportunityRankingTests(unittest.TestCase):
    def test_missing_timeframe_data_is_unrankable_not_neutral(self):
        settings = {"technical": {"minimum_history_rows": 60}}
        result = build_opportunity("EURUSD", {"1d": pd.DataFrame(), "4h": pd.DataFrame(), "1h": pd.DataFrame()}, settings)
        self.assertEqual(result["status"], "unrankable")
        self.assertIn("insufficient_or_invalid_ohlc_for_1d_4h_1h", result["missing_evidence"])

    def test_unknown_cost_never_becomes_zero_net_cost_or_active(self):
        def make_frame(periods, freq, hourly_trigger=False):
            idx = pd.date_range("2026-01-01T00:00:00Z", periods=periods, freq=freq)
            t = np.arange(periods)
            close = 100 + 0.12 * t + 2 * np.sin(t / 6)
            frame = pd.DataFrame({
                "Open": close - 0.15, "High": close + 0.5,
                "Low": close - 0.5, "Close": close, "Volume": 100,
            }, index=idx)
            if hourly_trigger:
                ema = frame["Close"].ewm(span=20, adjust=False).mean()
                for i in range(periods - 4, periods - 1):
                    frame.iloc[i, frame.columns.get_loc("Low")] = float(ema.iloc[i]) - 0.25
                frame.iloc[-1, frame.columns.get_loc("Open")] = float(frame["Close"].iloc[-1]) - 0.2
            return frame

        frames = {
            "1d": make_frame(140, "D"),
            "4h": make_frame(140, "4h"),
            "1h": make_frame(140, "h", hourly_trigger=True),
        }
        settings = {
            "technical": {"minimum_history_rows": 60, "ema_fast": 20, "ema_slow": 50,
                          "rsi_period": 14, "atr_period": 14, "stop_atr_multiple": 1.5},
            "risk": {"minimum_net_rr": 2.0, "stop_atr_buffer": 0.2},
            "ranking": {"weights": {"technical": 25, "net_rr": 20, "fundamental": 15,
                                    "news": 10, "data_quality": 15,
                                    "independent_evidence": 10, "liquidity": 5}},
        }
        result = build_opportunity("EURUSD", frames, settings)
        if result["setup_type"] is not None and result["gross_rr"] is not None:
            self.assertIsNone(result["net_rr"])
            self.assertNotEqual(result["status"], "active")
            self.assertIn("instrument_specific_round_trip_cost_not_configured", result["missing_evidence"])
            self.assertEqual(result["laplace_terminal_target"]["metric"], "probability_4h_close_beyond_target")
            self.assertEqual(result["laplace_terminal_target"]["sample_policy"], "consecutive_non_overlapping_4h_candles")
            self.assertFalse(result["laplace_terminal_target"]["calibrated"])
            self.assertTrue(result["laplace_terminal_target"]["use_in_ranking"])
            self.assertIn("laplace_probability", result["score_components"])

    def test_ranking_never_fills_ten_with_watchlist_or_conditional(self):
        rows = [
            {"symbol": "EURUSD", "status": "active", "score_adjusted": 91},
            {"symbol": "GBPUSD", "status": "conditional", "score_adjusted": 99},
            {"symbol": "USDJPY", "status": "watchlist", "score_adjusted": 100},
        ]
        result = rank_opportunities(rows, max_items=10)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["opportunities"][0]["symbol"], "EURUSD")
        self.assertEqual(result["conditional_count"], 1)
        self.assertEqual(result["watchlist_count"], 1)

    def test_ranking_applies_separate_penalty_to_highly_correlated_opportunities(self):
        idx = pd.date_range("2025-01-01", periods=50, freq="D", tz="UTC")
        base = pd.Series(np.linspace(-0.02, 0.02, 50), index=idx)
        rows = [
            {"symbol": "EURUSD", "status": "active", "score_raw": 90},
            {"symbol": "GBPUSD", "status": "active", "score_raw": 85},
        ]
        result = rank_opportunities(
            rows, returns_by_symbol={"EURUSD": base, "GBPUSD": base.copy()},
            correlation_threshold=0.85, correlation_penalty_points=10,
        )
        self.assertEqual(result["count"], 2)
        second = next(x for x in result["opportunities"] if x["symbol"] == "GBPUSD")
        self.assertEqual(second["score_raw"], 85)
        self.assertEqual(second["diversification_penalty_points"], 10)
        self.assertEqual(second["score_adjusted"], 75)
        self.assertEqual(result["correlation_checked_count"], 1)
        self.assertEqual(result["correlation_unavailable_count"], 0)
        first = next(x for x in result["opportunities"] if x["symbol"] == "EURUSD")
        self.assertEqual(first["diversification_penalty_points"], 0.0)

    def test_ranking_cap_is_hard_limited_to_ten(self):
        rows = [{"symbol": f"PAIR{i}", "status": "active", "score_adjusted": 80-i} for i in range(15)]
        result = rank_opportunities(rows, max_items=50)
        self.assertEqual(result["count"], 10)


if __name__ == "__main__":
    unittest.main()
