"""Laplace tail estimates for terminal returns; informational, not a trade signal."""
from __future__ import annotations

from typing import Any, Iterable

import numpy as np


def fit_laplace(returns: Iterable[float], min_samples: int = 100) -> dict[str, Any]:
    """Estimate location by the median and scale by mean absolute deviation.

    Returns are expected to be comparable, completed-period log returns. The
    caller is responsible for selecting the instrument, timeframe, and regime.
    """
    values = np.asarray(list(returns), dtype=float)
    values = values[np.isfinite(values)]
    if min_samples < 1:
        raise ValueError("min_samples must be at least one")
    if len(values) < min_samples:
        return {"status": "insufficient_history", "observations": int(len(values)), "mu": None, "b": None}
    mu = float(np.median(values))
    scale = float(np.mean(np.abs(values - mu)))
    if not np.isfinite(scale) or scale <= 0:
        return {"status": "degenerate_history", "observations": int(len(values)), "mu": mu, "b": None}
    return {"status": "ok", "observations": int(len(values)), "mu": mu, "b": scale}


def laplace_upper_tail(threshold: float, mu: float, scale: float) -> float | None:
    """Return P(X >= threshold) for a Laplace(mu, scale) distribution."""
    if not all(np.isfinite(value) for value in (threshold, mu, scale)) or scale <= 0:
        return None
    if threshold < mu:
        probability = 1.0 - 0.5 * np.exp((threshold - mu) / scale)
    else:
        probability = 0.5 * np.exp(-(threshold - mu) / scale)
    return float(np.clip(probability, 0.0, 1.0))


def estimate_terminal_target_probability(
    returns: Iterable[float],
    entry: float,
    target: float,
    direction: str,
    *,
    min_samples: int = 100,
) -> dict[str, Any]:
    """Estimate the probability of closing beyond a target after the sample horizon.

    This is a terminal-close probability, not the probability of touching a
    target before a stop. Bearish returns are sign-flipped before fitting.
    """
    if direction not in ("bullish", "bearish"):
        return {"status": "invalid_direction", "probability": None}
    if not all(np.isfinite(value) and value > 0 for value in (entry, target)):
        return {"status": "invalid_price", "probability": None}
    if (direction == "bullish" and target <= entry) or (direction == "bearish" and target >= entry):
        return {"status": "target_not_in_trade_direction", "probability": None}

    signed_returns = np.asarray(list(returns), dtype=float)
    if direction == "bearish":
        signed_returns = -signed_returns
    fitted = fit_laplace(signed_returns, min_samples=min_samples)
    if fitted["status"] != "ok":
        return {**fitted, "probability": None, "threshold": float(abs(np.log(target / entry)))}

    threshold = float(abs(np.log(target / entry)))
    probability = laplace_upper_tail(threshold, fitted["mu"], fitted["b"])
    return {
        **fitted,
        "probability": probability,
        "threshold": threshold,
        "directional_mu": fitted["mu"],
        "scale": fitted["b"],
    }
