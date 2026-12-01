"""How far did our coins rise after we bought them? (Abdullah 2026-12-01)

For every closed wave position (paper and live, BUY followed by its SELLs), from the pool's
5-minute candles (hourly when no 5-minute data): the highest price while we held it and within
24 h of the entry, the lowest price before that peak, and what we actually realised. Shows how
much of the move the strategy captured. Research only.
"""
import statistics
from html import escape


def group_positions(rows: list[dict]) -> list[dict]:
    """paper_trades rows (time-ordered) -> closed positions per (mode, mint)."""
    open_: dict = {}
    out = []
    for r in rows:
        mode = r.get("mode") or "paper"
        if mode not in ("paper", "live"):
            continue
        k = (mode, r["mint"])
        side = str(r["side"]).upper()
        ts = r["created_at"].timestamp() if hasattr(r["created_at"], "timestamp") else float(r["created_at"])
        if side == "BUY":
            open_[k] = {"mode": mode, "mint": r["mint"], "symbol": r.get("symbol") or "?", "entry": r["price"],
                        "usd": r["usd"], "opened": ts, "pnl": 0.0, "closed": None, "reasons": []}
        elif side == "SELL" and k in open_:
            p = open_[k]
            p["pnl"] += r.get("pnl_usd") or 0.0
            p["reasons"].append(r.get("reason") or "")
            p["closed"] = ts
            # a position is closed when its full quantity is sold: TP1 sells half, so wait
            # for a non-TP1 exit
            if "الهدف 1" not in (r.get("reason") or ""):
                out.append(open_.pop(k))
    return out


def excursion(pos: dict, candles: list) -> dict | None:
    """candles: [(ts, o, h, l, c)] of the pool, any timeframe."""
    e = pos["entry"]
    if not e or not candles:
        return None
    hold = [c for c in candles if pos["opened"] - 300 < c[0] <= pos["closed"]]
    day = [c for c in candles if pos["opened"] - 300 < c[0] <= pos["opened"] + 86400]
    if not hold:
        return None
    peak_hold = max(c[2] for c in hold)
    peak_day = max(c[2] for c in day) if day else peak_hold
    i_peak = max(range(len(day)), key=lambda i: day[i][2]) if day else 0
    low_before = min(c[3] for c in day[: i_peak + 1]) if day else min(c[3] for c in hold)
    return {"symbol": pos["symbol"], "mode": pos["mode"], "realised": pos["pnl"] / pos["usd"] if pos["usd"] else 0.0,
            "peak_hold": peak_hold / e - 1, "peak_day": peak_day / e - 1, "low_before_peak": low_before / e - 1}


def _s(xs):
    return (statistics.mean(xs), statistics.median(xs)) if xs else (0.0, 0.0)


def format_excursions(rows: list[dict], n_positions: int) -> str:
    if not rows:
        return "لا توجد صفقات مغلقة ببيانات أسعار كافية."
    real = [r["realised"] for r in rows]
    ph = [r["peak_hold"] for r in rows]
    pd = [r["peak_day"] for r in rows]
    lo = [r["low_before_peak"] for r in rows]

    def pct(a):
        return f"متوسط {a[0]*100:+.1f}% · وسيط {a[1]*100:+.1f}%"

    def share(xs, t):
        return sum(1 for x in xs if x >= t) / len(xs) * 100
    L = [f"📐 <b>كم ارتفعت عملاتنا بعد شرائنا؟</b> ({len(rows)} صفقة مغلقة من {n_positions}، ورقي + حقيقي، "
         "من شموع 5 دقائق أو الساعة)",
         f"• ما حققناه فعلاً: {pct(_s(real))}",
         f"• أعلى ارتفاع أثناء احتفاظنا بها: {pct(_s(ph))}",
         f"• أعلى ارتفاع خلال 24 ساعة من الشراء: {pct(_s(pd))}",
         f"• أدنى هبوط قبل تلك القمة: {pct(_s(lo))}",
         f"• نسبة الصفقات التي ارتفعت بعد شرائنا: ≥5% {share(pd, 0.05):.0f}% · ≥10% {share(pd, 0.10):.0f}% · "
         f"≥20% {share(pd, 0.20):.0f}% · ≥30% {share(pd, 0.30):.0f}%",
         f"• لم ترتفع أكثر من 2% أبداً: {sum(1 for x in pd if x < 0.02) / len(pd) * 100:.0f}%"]
    best = sorted(rows, key=lambda r: -r["peak_day"])[:5]
    L.append("أكبر الارتفاعات بعد شرائنا: " + " · ".join(
        f"{escape(r['symbol'])} {r['peak_day']*100:+.0f}% (أخذنا {r['realised']*100:+.0f}%)" for r in best))
    L.append("ℹ️ القمة من أعلى سعر في الشمعة، فهي حد أقصى نظري؛ لا يمكن البيع عند القمة دائماً.")
    return "\n".join(L)
