"""Walk-forward validation for four-hour terminal-target probabilities."""
from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from src.analysis.laplace_tail import estimate_terminal_target_probability


def non_overlapping_log_returns(hourly_close: pd.Series, horizon_bars: int = 4) -> pd.Series:
    """Build epoch-aligned, non-overlapping log returns from hourly closes."""
    if not isinstance(hourly_close, pd.Series) or not isinstance(hourly_close.index, pd.DatetimeIndex):
        return pd.Series(dtype=float)
    if horizon_bars < 1:
        return pd.Series(dtype=float)
    close = pd.to_numeric(hourly_close, errors="coerce").copy()
    if close.index.tz is None:
        close.index = close.index.tz_localize("UTC")
    else:
        close.index = close.index.tz_convert("UTC")
    close = close[~close.index.duplicated(keep="last")].sort_index()
    prior = close.shift(horizon_bars)
    prior_times = pd.Series(close.index, index=close.index).shift(horizon_bars)
    elapsed = pd.Series(close.index, index=close.index) - prior_times
    horizon = pd.Timedelta(hours=horizon_bars)
    epoch_aligned = (close.index.asi8 % horizon.value) == 0
    valid = (elapsed == horizon) & epoch_aligned & (close > 0) & (prior > 0)
    returns = np.log(close / prior).where(valid).replace([np.inf, -np.inf], np.nan).dropna()
    returns.name = f"{horizon_bars}h_log_return_non_overlapping"
    return returns


def _probability_metrics(probabilities: list[float], outcomes: list[int], bins: int = 10) -> dict[str, Any]:
    if not probabilities:
        return {"forecast_count": 0, "brier_score": None, "log_loss": None, "reliability_bins": []}
    p = np.clip(np.asarray(probabilities, dtype=float), 1e-12, 1.0 - 1e-12)
    y = np.asarray(outcomes, dtype=float)
    edges = np.linspace(0.0, 1.0, max(1, int(bins)) + 1)
    reliability = []
    for index in range(len(edges) - 1):
        mask = (p >= edges[index]) & (p < edges[index + 1])
        if index == len(edges) - 2:
            mask |= p == 1.0
        if not mask.any():
            continue
        reliability.append({
            "lower_bound": round(float(edges[index]), 4),
            "upper_bound": round(float(edges[index + 1]), 4),
            "forecast_mean": round(float(p[mask].mean()), 6),
            "observed_frequency": round(float(y[mask].mean()), 6),
            "count": int(mask.sum()),
        })
    return {
        "forecast_count": int(len(p)),
        "event_frequency": round(float(y.mean()), 6),
        "brier_score": round(float(np.mean((p - y) ** 2)), 8),
        "log_loss": round(float(-np.mean(y * np.log(p) + (1.0 - y) * np.log(1.0 - p))), 8),
        "reliability_bins": reliability,
    }


def evaluate_laplace_walk_forward(
    signals: pd.DataFrame,
    hourly_close: pd.Series,
    *,
    horizon_bars: int = 4,
    min_history: int = 100,
    max_history: int = 500,
    min_forecasts: int = 30,
    reliability_bins: int = 10,
) -> dict[str, Any]:
    """Evaluate stored target forecasts using only prior returns and future closes.

    `signals` must contain `signal_time`, `entry`, `target`, and `direction`.
    Signal timestamps identify the last completed hourly candle used by the
    signal. Forecast outcomes are settled exactly `horizon_bars` later.
    Consecutive forecast outcome windows may not overlap.
    """
    required = {"signal_time", "entry", "target", "direction"}
    if signals is None or signals.empty or not required.issubset(signals.columns):
        return {"status": "invalid_signals", "forecast_count": 0, "forecasts": []}
    if not isinstance(hourly_close, pd.Series) or not isinstance(hourly_close.index, pd.DatetimeIndex):
        return {"status": "invalid_hourly_close", "forecast_count": 0, "forecasts": []}
    if horizon_bars < 1 or min_history < 1 or max_history < min_history or min_forecasts < 1:
        return {"status": "invalid_parameters", "forecast_count": 0, "forecasts": []}

    close = pd.to_numeric(hourly_close, errors="coerce").copy()
    if close.index.tz is None:
        close.index = close.index.tz_localize("UTC")
    else:
        close.index = close.index.tz_convert("UTC")
    close = close[~close.index.duplicated(keep="last")].sort_index()
    close = close[(close > 0) & np.isfinite(close)]
    if close.empty:
        return {"status": "no_valid_hourly_close", "forecast_count": 0, "forecasts": []}

    returns = non_overlapping_log_returns(close, horizon_bars=horizon_bars)
    rows = signals.copy()
    rows["signal_time"] = pd.to_datetime(rows["signal_time"], utc=True, errors="coerce")
    rows = rows.dropna(subset=["signal_time"]).sort_values("signal_time")
    forecasts: list[dict[str, Any]] = []
    skipped: dict[str, int] = {}
    last_settlement: pd.Timestamp | None = None
    horizon = pd.Timedelta(hours=horizon_bars)

    for row in rows.itertuples(index=False):
        timestamp = row.signal_time
        if timestamp not in close.index:
            skipped["signal_close_missing"] = skipped.get("signal_close_missing", 0) + 1
            continue
        settlement_time = timestamp + horizon
        if last_settlement is not None and timestamp < last_settlement:
            skipped["overlapping_forecast_window"] = skipped.get("overlapping_forecast_window", 0) + 1
            continue
        if settlement_time not in close.index:
            skipped["future_close_missing"] = skipped.get("future_close_missing", 0) + 1
            continue
        entry, target = float(row.entry), float(row.target)
        direction = str(row.direction)
        history = returns.loc[returns.index <= timestamp].tail(max_history)
        if len(history) < min_history:
            skipped["insufficient_non_overlapping_history"] = skipped.get("insufficient_non_overlapping_history", 0) + 1
            continue
        model = estimate_terminal_target_probability(
            history.to_numpy(), entry, target, direction, min_samples=min_history
        )
        if model.get("status") != "ok" or model.get("probability") is None:
            skipped[model.get("status", "invalid_model_input")] = skipped.get(model.get("status", "invalid_model_input"), 0) + 1
            continue

        signed_history = history.to_numpy(dtype=float)
        if direction == "bearish":
            signed_history = -signed_history
        threshold = float(model["threshold"])
        gaussian_std = float(np.std(signed_history, ddof=1))
        gaussian_mu = float(np.mean(signed_history))
        gaussian_probability = (
            0.5 * math.erfc((threshold - gaussian_mu) / (gaussian_std * math.sqrt(2.0)))
            if gaussian_std > 0 else float(1.0 if gaussian_mu >= threshold else 0.0)
        )
        empirical_probability = (float(np.count_nonzero(signed_history >= threshold)) + 0.5) / (len(signed_history) + 1.0)

        realized_log_return = float(np.log(float(close.loc[settlement_time]) / entry))
        if direction == "bearish":
            realized_log_return = -realized_log_return
        outcome = int(realized_log_return >= threshold)
        forecasts.append({
            "signal_time": timestamp.isoformat(),
            "settlement_time": settlement_time.isoformat(),
            "direction": direction,
            "threshold_log_return": threshold,
            "history_count": int(len(history)),
            "laplace_probability": float(model["probability"]),
            "gaussian_probability": float(np.clip(gaussian_probability, 0.0, 1.0)),
            "empirical_probability": float(np.clip(empirical_probability, 0.0, 1.0)),
            "outcome": outcome,
        })
        last_settlement = settlement_time

    model_names = ("laplace", "gaussian", "empirical")
    metrics = {
        name: _probability_metrics(
            [row[f"{name}_probability"] for row in forecasts],
            [row["outcome"] for row in forecasts],
            bins=reliability_bins,
        )
        for name in model_names
    }
    count = len(forecasts)
    return {
        "status": "evaluated" if count >= min_forecasts else "insufficient_sample",
        "forecast_count": count,
        "minimum_forecasts": min_forecasts,
        "horizon_bars": horizon_bars,
        "base_timeframe": "1h",
        "history_policy": "up_to_500_epoch_aligned_non_overlapping_horizon_returns; strictly prior to each signal",
        "outcome_policy": "close exactly horizon_bars after signal_time; overlapping forecast windows skipped",
        "metrics": metrics,
        "skipped": skipped,
        "forecasts": forecasts,
        "warning": "Research validation only. Forecasts must be generated from the exact strategy rules and completed candles available at each signal time; this evaluator does not prove profitability or model stationarity.",
    }
