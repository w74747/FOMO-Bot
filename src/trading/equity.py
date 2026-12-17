"""Total real balance (wallet SOL + open live positions at Jupiter prices) and its history.

Abdullah 2026-12-18: show the total balance on every open/close message and in the daily
report with the change over 24 h. Snapshots are kept hourly in Redis meta "equity_hist".
The 24 h change includes any deposit or withdrawal made in that window.
"""
from __future__ import annotations

import json
import time

from src.trading.wallet import LAMPORTS

HIST_KEY = "equity_hist"
KEEP_DAYS = 8


async def live_equity(state, live_broker, jupiter, prices: dict | None = None) -> dict | None:
    """{"total", "sol", "sol_usd", "tokens_usd", "n"} in dollars, or None without a live broker
    or a SOL price."""
    if live_broker is None:
        return None
    sol_usd = getattr(live_broker, "sol_usd", None)
    if not sol_usd:
        raw = await state.get_meta("sol_usd")
        sol_usd = float(raw) if raw else None
    if not sol_usd:
        return None
    sol = await live_broker.wallet.sol_balance() / LAMPORTS
    positions = await state.get_positions("live")
    prices = dict(prices or {})
    missing = [m for m in positions if not (prices.get(m) or {}).get("price")]
    if missing:
        prices.update(await jupiter.prices(missing))
    tokens_usd = 0.0
    for mint, pos in positions.items():
        price = (prices.get(mint) or {}).get("price")
        if price is None:
            price = pos.get("entry_price") or 0.0       # no quote: value at cost basis
        qty = pos.get("remaining_qty") or 0
        tokens_usd += qty / 10 ** (pos.get("decimals") or 0) * price
    return {"total": sol * sol_usd + tokens_usd, "sol": sol, "sol_usd": sol_usd,
            "tokens_usd": tokens_usd, "n": len(positions)}


async def load_hist(state) -> list[list[float]]:
    raw = await state.get_meta(HIST_KEY)
    try:
        return json.loads(raw) if raw else []
    except ValueError:
        return []


async def record(state, total: float, now: float | None = None, min_gap_sec: float = 3300) -> bool:
    """Append a snapshot unless the last one is younger than min_gap_sec."""
    now = now or time.time()
    hist = await load_hist(state)
    if hist and now - hist[-1][0] < min_gap_sec:
        return False
    hist.append([now, round(total, 4)])
    hist = [h for h in hist if now - h[0] <= KEEP_DAYS * 86400]
    await state.set_meta(HIST_KEY, json.dumps(hist))
    return True


async def change(state, total: float, hours: float = 24, now: float | None = None,
                 tolerance_h: float = 3) -> dict | None:
    """Change vs the snapshot closest to `hours` ago (must be within tolerance_h)."""
    now = now or time.time()
    target = now - hours * 3600
    hist = await load_hist(state)
    if not hist:
        return None
    ts, old = min(hist, key=lambda h: abs(h[0] - target))
    if abs(ts - target) > tolerance_h * 3600 or not old:
        return None
    return {"old": old, "usd": total - old, "pct": (total / old - 1) * 100, "ts": ts}


def line(eq: dict) -> str:
    return (f"💼 الرصيد الإجمالي: <b>{eq['total']:.2f}$</b> "
            f"({eq['sol']:.3f} SOL + عملات مفتوحة {eq['tokens_usd']:.2f}$)")
