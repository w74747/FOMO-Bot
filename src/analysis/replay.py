"""Missed-trade replay (research only, 2026-12-10): why did a watched coin rise without a buy?

For each hour the hourly shadow back-test is re-run on the pool candles closed before that hour
(the verdict and levels live used), then the monitor's rules are replayed on our 1-minute Jupiter
prices: new high moves the plan up; arm at <= entry (shadow ok, not stale); a close <= stop breaks
the wave; buy on a +bounce from the lowest price unless the price is already > 5% above the entry
(the "bounced too far" rule) or > MAX_DROP_48H below the 48 h reference. Live polls every 2 s,
so a 1-minute replay can miss very short dips/bounces: it explains, it does not prove."""
from src.analysis.shadow import SHADOW_WHY_AR, shadow_states
from src.trading.strategy import levels as plan_levels
from src.trading.strategy import StrategyParams


def replay_coin(raw_hourly: list[tuple], liq: float, prices: list[tuple[int, float]], params: dict,
                pos_usd: float, fee_usd: float, bt_kw: dict, start: int, end: int,
                bounce: float = 0.02, max_drop_48h: float = 0.0) -> dict:
    known = set(StrategyParams.__dataclass_fields__)
    p = StrategyParams(**{k: v for k, v in params.items() if k in known})
    prices = sorted(x for x in prices if start <= x[0] < end)
    ev: list[tuple] = []
    why_hours: dict[str, int] = {}
    item: dict | None = None
    status, low, blocked, hold_until = "waiting", None, False, 0
    hold: dict = {}
    closest = None                         # lowest price / entry-at-the-time - 1
    k = 0
    for H in range(start - start % 3600, end, 3600):
        cs = [c for c in raw_hourly if c[0] < H]
        st = shadow_states({"m": (cs, liq)}, params, pos_usd, fee_usd, bt_kw, now=H)["m"]
        ok = bool(st.get("ok"))
        why_hours[st.get("why") or "ok"] = why_hours.get(st.get("why") or "ok", 0) + 1
        if ok:
            moved = item is None or abs(st["entry"] - item["entry"]) / item["entry"] > 0.001
            item = {kk: st[kk] for kk in ("ref_high", "entry", "stop", "tp1", "median_drop", "median_rise",
                                         "time_stop_hours", "ref48")}
            blocked = False
            if moved and status == "armed" and (low or 0) > item["entry"]:
                status, low = "waiting", None
        elif status == "armed":
            status, low = "waiting", None
        while k < len(prices) and prices[k][0] < H + 3600:
            ts, px = prices[k]
            k += 1
            if status == "holding":
                if px >= hold["tp1"] or px <= hold["stop"] or ts >= hold_until:
                    r = "tp1" if px >= hold["tp1"] else "stop" if px <= hold["stop"] else "time"
                    ev.append((ts, "exit", px, r))
                    status, low = "waiting", None
                continue
            if item is None:
                continue
            if px > item["ref_high"]:
                lv = plan_levels(px, item["median_drop"], item["median_rise"], p)
                item.update(ref_high=px, entry=lv["entry"], stop=lv["stop"], tp1=lv["tp1"])
                status, low, blocked = "waiting", None, False
            gap = px / item["entry"] - 1
            if ok and not blocked:
                closest = gap if closest is None else min(closest, gap)
            stale = px <= item["stop"] or px < item["ref_high"] * (1 - 2 * item["median_drop"])
            if status == "waiting":
                if px <= item["entry"] and ok and not blocked and not stale:
                    status, low = "armed", px
                    ev.append((ts, "armed", px, item["entry"]))
            elif status == "armed":
                low = min(low, px)
                if px <= item["stop"]:
                    ev.append((ts, "stop_before_entry", px, item["stop"]))
                    status, low, blocked = "waiting", None, True
                elif px >= low * (1 + bounce):
                    if px > item["entry"] * 1.05:
                        ev.append((ts, "bounced_too_far", px, item["entry"]))
                        status, low = "waiting", None
                    elif max_drop_48h and item.get("ref48") and px < item["ref48"] * (1 - max_drop_48h):
                        ev.append((ts, "crash_filter", px, item["ref48"]))
                        status, low = "waiting", None
                    else:
                        ev.append((ts, "buy", px, item["entry"]))
                        hold.clear()
                        hold.update(item)
                        hold_until = ts + item["time_stop_hours"] * 3600
                        status = "holding"
    span = (prices[-1][0] - prices[0][0]) / 60 + 1 if prices else 0
    peak = max((x[1] for x in prices), default=0)
    trough = min((x[1] for x in prices), default=0)
    return {"events": ev, "why_hours": why_hours, "closest": closest, "minutes": len(prices),
            "coverage": len(prices) / span if span else 0, "range": (trough, peak)}


EVENT_AR = {"armed": "دخل منطقة الشراء", "buy": "شراء", "exit": "خروج",
            "bounced_too_far": "ارتداد سريع تجاوز المستوى بأكثر من 5% (لا شراء)",
            "stop_before_entry": "كسر الوقف قبل الشراء", "crash_filter": "فلتر الانهيار منع الشراء"}


def format_replay(sym: str, res: dict, real_buys: list[int]) -> str:
    from datetime import datetime, timezone

    def t(ts):
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%d/%m %H:%M")
    counts: dict[str, int] = {}
    for e in res["events"]:
        counts[e[1]] = counts.get(e[1], 0) + 1
    why = " · ".join(f"{SHADOW_WHY_AR.get(k, 'جاهزة') if k != 'ok' else 'جاهزة'} {v} س"
                     for k, v in sorted(res["why_hours"].items(), key=lambda x: -x[1]))
    lo, hi = res["range"]
    L = [f"🔍 <b>{sym}</b>: نطاق السعر {lo:.3g} – {hi:.3g} ({hi / lo * 100 - 100 if lo else 0:+.0f}%) · "
         f"أسعار الدقيقة متوفرة {res['coverage']:.0%}",
         f"   حالة الاختبار بالساعة: {why}"]
    if res["closest"] is not None:
        L.append(f"   أقرب اقتراب من مستوى الشراء (وقتها): {res['closest'] * 100:+.1f}%"
                 + (" ← لم يصل المستوى أبداً" if res["closest"] > 0 else ""))
    L.append("   الأحداث: " + (" · ".join(f"{EVENT_AR.get(k, k)} ×{v}" for k, v in counts.items()) or "لا شيء")
             + f" · شراء فعلي من البوت ×{len(real_buys)}")
    for e in res["events"][:12]:
        if e[1] in ("buy", "bounced_too_far", "stop_before_entry", "crash_filter"):
            L.append(f"   • {t(e[0])} UTC {EVENT_AR.get(e[1], e[1])} عند {e[2]:.4g}")
    return "\n".join(L)
