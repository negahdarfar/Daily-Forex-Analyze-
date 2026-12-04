"""Read-only MCP market-data adapters.

The first production adapter targets CohenD/fin-data-mcp's public OKX
candlestick tool. It is intentionally limited to crypto OHLC; ECB reference
rates and macro series are not misrepresented as tradable OHLC candles.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from datetime import datetime, timezone
from typing import Any

import pandas as pd


_BARS = {
    "1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m",
    "1h": "1H", "2h": "2H", "4h": "4H", "6h": "6H",
    "12h": "12H", "1d": "1D", "1w": "1W", "1mo": "1M",
}
_CACHE: dict[tuple[str, str, int], tuple[float, dict[str, Any]]] = {}
_MAX_TOOL_CANDLES = 100


def _bounded_candle_limit(limit: int) -> int:
    """Stay below fin-data-mcp's 25k text-response limit."""
    return min(max(int(limit), 2), _MAX_TOOL_CANDLES)


def _exception_detail(exc: BaseException) -> str:
    """Unwrap Python 3.11 exception groups so provider failures remain actionable."""
    if isinstance(exc, BaseExceptionGroup):
        nested = " | ".join(_exception_detail(item) for item in exc.exceptions)
        return nested or type(exc).__name__
    return f"{type(exc).__name__}: {exc}"


def _unwrap_tool_payload(value: Any) -> Any:
    """Unwrap the MCP server's structuredContent wrapper for array results."""
    if isinstance(value, dict) and isinstance(value.get("data"), list):
        return value["data"]
    return value


def _decode_tool_result(result: Any) -> Any:
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, (dict, list)):
        return _unwrap_tool_payload(structured)
    content = getattr(result, "content", None) or []
    previews: list[str] = []
    for item in content:
        text = getattr(item, "text", None)
        if isinstance(text, str):
            compact = " ".join(text.split())
            if compact:
                previews.append(compact[:240])
            if compact.lower().startswith("error:"):
                raise ValueError(f"MCP tool returned an error: {compact[:240]}")
            if "[truncated " in compact.lower():
                raise ValueError("MCP server truncated the tool result at its character limit")
            try:
                return _unwrap_tool_payload(json.loads(text))
            except json.JSONDecodeError:
                continue
    detail = f"; response: {previews[0]}" if previews else ""
    raise ValueError(f"MCP tool returned no structured JSON content{detail}")


def normalize_okx_candles(
    payload: Any, symbol: str, interval: str
) -> dict[str, Any] | None:
    """Validate confirmed OKX bars and normalize to the engine's OHLCV shape."""
    if not isinstance(payload, list) or not payload:
        return None
    rows: list[dict[str, Any]] = []
    now = pd.Timestamp(datetime.now(timezone.utc))
    for item in payload:
        if not isinstance(item, (list, tuple)) or len(item) < 9:
            continue
        try:
            stamp = pd.to_datetime(int(item[0]), unit="ms", utc=True)
            values = [float(item[i]) for i in range(1, 6)]
            opened, high, low, close, volume = values
            if str(item[8]) != "1" or stamp > now:
                continue
            if any(not pd.notna(v) or v <= 0 for v in values[:4]):
                continue
            if high < max(opened, close, low) or low > min(opened, close, high):
                continue
            if not pd.notna(volume) or volume < 0:
                continue
            rows.append({
                "Datetime": stamp, "Open": opened, "High": high,
                "Low": low, "Close": close, "Volume": volume,
            })
        except (TypeError, ValueError, OverflowError):
            continue
    if not rows:
        return None
    frame = pd.DataFrame(rows).set_index("Datetime").sort_index()
    frame = frame[~frame.index.duplicated(keep="last")]
    last_stamp = frame.index[-1]
    if interval in {"1m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h"}:
        close_stamp = last_stamp + pd.Timedelta(minutes={"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "2h": 120, "4h": 240, "6h": 360, "12h": 720}[interval])
    elif interval == "1d":
        close_stamp = last_stamp + pd.Timedelta(days=1)
    elif interval == "1w":
        close_stamp = last_stamp + pd.Timedelta(weeks=1)
    elif interval == "1mo":
        close_stamp = last_stamp + pd.DateOffset(months=1)
    else:
        close_stamp = last_stamp
    return {
        "symbol": symbol,
        "status": "available",
        "provider": "OKX via fin-data-mcp",
        "source_protocol": "MCP stdio / tools.call",
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "market_timestamp": close_stamp.isoformat(),
        "market_timestamp_basis": "confirmed_bar_open_plus_interval_close_estimate",
        "close": float(frame["Close"].iloc[-1]),
        "high": float(frame["High"].iloc[-1]),
        "low": float(frame["Low"].iloc[-1]),
        "volume": float(frame["Volume"].iloc[-1]),
        "history": frame,
        "sources_checked": ["CohenD/fin-data-mcp", "OKX"],
    }


def _mcp_server_command() -> tuple[str, list[str]]:
    """Use a locally built, pinned server in CI; retain the upstream npx fallback."""
    entrypoint = os.getenv("KOROUSH_FIN_DATA_MCP_ENTRYPOINT", "").strip()
    if entrypoint:
        return "node", [entrypoint]
    return "npx", ["--yes", "github:CohenD/fin-data-mcp"]


async def _call_crypto_candles(inst_id: str, bar: str, limit: int) -> Any:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    command, args = _mcp_server_command()
    params = StdioServerParameters(
        command=command,
        args=args,
        env={**os.environ, "NO_COLOR": "1"},
    )
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            result = await session.call_tool(
                "crypto_candles",
                {"instId": inst_id, "bar": bar, "limit": _bounded_candle_limit(limit)},
            )
            if getattr(result, "isError", False):
                raise RuntimeError("fin-data-mcp crypto_candles returned an MCP error")
            return _decode_tool_result(result)


def fetch_mcp_crypto_history(
    symbol: str, interval: str = "1d", limit: int = 300, timeout: int = 45
) -> dict[str, Any] | None:
    """Fetch public OKX OHLC through MCP; disabled unless explicitly enabled."""
    if os.getenv("KOROUSH_FIN_DATA_MCP_ENABLED", "false").strip().lower() not in {"1", "true", "yes"}:
        return None
    entrypoint = os.getenv("KOROUSH_FIN_DATA_MCP_ENTRYPOINT", "").strip()
    require_local = os.getenv("KOROUSH_FIN_DATA_MCP_REQUIRE_LOCAL_ENTRYPOINT", "false").strip().lower() in {"1", "true", "yes"}
    if (require_local and not entrypoint) or (entrypoint and not os.path.isfile(entrypoint)):
        return {
            "symbol": symbol, "status": "unavailable",
            "provider": "OKX via fin-data-mcp",
            "reason": "The pinned local MCP server entrypoint is missing; using other configured sources.",
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "sources_checked": ["CohenD/fin-data-mcp", "OKX"],
        }
    command, _ = _mcp_server_command()
    if shutil.which(command) is None:
        return None
    bar = _BARS.get(interval)
    if bar is None:
        return None
    inst_id = symbol.upper().replace("/", "-").replace("_", "-")
    quote_proxy = False
    if "-" not in inst_id and inst_id.endswith("USD"):
        inst_id = inst_id[:-3] + "-USDT"
        quote_proxy = True
    elif "-" not in inst_id and inst_id.endswith("USDT"):
        inst_id = inst_id[:-4] + "-USDT"
    if not inst_id.endswith("-USDT"):
        return None
    cache_key = (inst_id, bar, _bounded_candle_limit(limit))
    now = time.monotonic()
    cached = _CACHE.get(cache_key)
    if cached and now < cached[0]:
        return cached[1]
    try:
        payload = asyncio.run(asyncio.wait_for(
            _call_crypto_candles(inst_id, bar, cache_key[2]),
            timeout=max(5, min(int(timeout), 60)),
        ))
        result = normalize_okx_candles(payload, symbol, interval)
        if result is not None:
            if quote_proxy:
                result["market_quote_currency"] = "USDT"
                result["quote_currency_proxy"] = True
                result["quote_proxy_note"] = "OKX USDT-quoted spot proxy; not an exact USD-quoted instrument."
            _CACHE[cache_key] = (now + 45, result)
        return result
    except Exception as exc:
        return {
            "symbol": symbol,
            "status": "error",
            "provider": "OKX via fin-data-mcp",
            "reason": _exception_detail(exc)[:400],
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "sources_checked": ["CohenD/fin-data-mcp", "OKX"],
        }
