"""Strategy variants on the honest 5-minute model (research, 2026-11-30, Abdullah: "try things
that can give different results").

All variants keep the brain on hourly candles (wave stats, score gate, refit every 24 h,
walk-forward) and decide every entry and exit at a 5-minute close (no lookahead, at most 5 min
late vs live), A/B by pool hash:

Entries
- "dip": the current idea (zone touched at a 5-min close, buy a later close >= lowest + bounce).
- "breakout": momentum, the opposite idea: buy the first 5-min close >= 1% above the highest
  close of the previous BREAKOUT_LOOKBACK_H hours (last hour excluded): coins that rise
  without dipping first.

Exits
- "current": half at TP1, trail the rest, stop, time stop.
- "trail": ride the move and sell everything at once when price falls `trail` below its peak
  (Abdullah's idea), plus the initial stop; optional time stop.
- time stop multiplier (0 = none).
- hour_cut: at the first hourly close after a dip entry, sell if that hourly candle's body
  does not confirm the bounce (what the hourly back-test would have required).
"""
from html import escape
import bisect
import statistics
from dataclasses import fields

from src.analysis.backtest import _close_entry
from src.analysis.optimizer import split_of
from src.analysis.waves import clean_candles, score, wave_stats
from src.data.models import Candle
from src.trading.strategy import StrategyParams, build_plan, levels, side_cost, time_stop_hours, trail_pct, trailing_stop

WARMUP_H = 240
REFIT_H = 24
BREAKOUT_LOOKBACK_H = 24


def run_variant(hourly: list[Candle], fine: list[Candle], p: StrategyParams, liq: float, pos_usd: float,
                fee_usd: float, *, entry: str = "dip", exit: str = "current", trail: float | None = None,
                time_mult: float | None = None, hour_cut: bool = False, bounce: float = 0.02,
                tp: float | None = None, stop_pct: float | None = None, detail: list | None = None,
                min_dip: float = 0.0, min_wave: float = 0.0, block_after_cancel: bool = True,
                max_drop_48h: float = 0.0, wave_band: tuple[float, float] | None = None,
                slip: float = 0.007, cache: dict | None = None) -> list[float]:
    if len(hourly) < WARMUP_H + 24 or not fine:
        return []
    cost_side = side_cost(pos_usd, liq)
    fee = fee_usd / max(pos_usd, 1e-9)
    closes_at = [c.ts + 3600 for c in hourly]
    out: list[float] = []
    stats = fit_at = None
    tradeable = blocked = False
    listed = False                     # wave_band=(enter, exit): in at >= enter, out only below exit
    ref_high = armed_low = pos = None
    ref_ts = None
    recent: list[Candle] = []                      # 5-min closes for the breakout look-back
    look = BREAKOUT_LOOKBACK_H * 12

    for bar in fine:
        recent.append(bar)
        if len(recent) > look + 1:
            recent.pop(0)
        h = bisect.bisect_right(closes_at, bar.ts)
        if h < WARMUP_H:
            continue
        if fit_at is None or h - fit_at >= REFIT_H:
            fit_at = h
            key = (h, p.zigzag_pct)
            if cache is not None and key in cache:
                stats = cache[key]
            else:
                stats = wave_stats(hourly[:h], p.zigzag_pct)
                if cache is not None:
                    cache[key] = stats
            if wave_band and stats:
                enter_at, exit_at = wave_band
                listed = stats.median_drop >= (exit_at if listed else enter_at)
                gate = score(stats, liq, p.max_cycle_hours, min_median_drop=0.0)[1]
                if not listed:
                    gate = gate + ["wave band"]
            else:
                gate = score(stats, liq, p.max_cycle_hours)[1] if stats else ["no stats"]
            tradeable = bool(stats) and not gate and build_plan(
                stats.last_high, stats.median_drop, stats.median_rise, stats.avg_cycle_hours,
                liq, pos_usd, p, fee_usd) is not None
            if stats and pos is None:
                ref_high, blocked, armed_low = stats.last_high, False, None
                ref_ts = bar.ts
        if not stats or stats.n_cycles < 3 or stats.median_drop <= 0 or stats.median_rise <= 0:
            continue

        if pos is None:
            if ref_high is None:
                ref_high = stats.last_high
            if bar.h > ref_high:
                ref_high, blocked, armed_low, ref_ts = bar.h, False, None, bar.ts
            if not tradeable or stats.median_drop < min_wave:
                continue
            fill = None
            if entry == "dip":
                if blocked:
                    continue
                lv = levels(ref_high, stats.median_drop, stats.median_rise, p)
                if armed_low is None and (bar.c <= lv["stop"] or bar.c < ref_high * (1 - 2 * stats.median_drop)):
                    continue
                prev_low = armed_low
                f, armed_low = _close_entry(bar, lv, bounce, slip, armed_low)
                if f == "cancel":
                    # live rule: a wave that broke the stop before the bounce waits for a new high;
                    # block_after_cancel=False re-arms as soon as the price is back above the stop
                    if block_after_cancel:
                        blocked = True
                    else:
                        armed_low = None
                    continue
                if f is None or f == "missed":
                    continue
                if min_dip and 1 - f / ref_high < min_dip:
                    continue                      # bounce came before a deep enough dip: skip it
                if max_drop_48h and h >= 48 and f < hourly[h - 48].c * (1 - max_drop_48h):
                    continue                      # crash filter, as in backtest()
                fill = f
                scale = fill / lv["entry"]
                stop, tp1, tp2 = lv["stop"] * scale, lv["tp1"] * scale, lv["tp2"] * scale
                if stop_pct is not None:
                    stop = fill * (1 - stop_pct)
            else:  # breakout
                if len(recent) <= look:
                    continue
                # first 5-min close >= 1% above the highest close of the look-back window, not
                # counting the last hour (so a steady climb inside the hour is not a "breakout")
                thr = max(c.c for c in recent[:-12]) * 1.01
                if bar.c < thr or recent[-2].c >= thr:
                    continue
                fill = bar.c * (1 + slip)
                stop_pct = max(p.min_stop_pct, stats.median_drop * p.stop_drop_factor)
                stop = fill * (1 - stop_pct)
                tp1 = fill * (1 + stats.median_rise * p.tp1_factor)
                tp2 = fill * (1 + stats.median_rise * p.tp2_factor)
            tm = p.time_stop_factor if time_mult is None else time_mult
            ts_h = time_stop_hours(stats.avg_cycle_hours, p.max_cycle_hours, tm) if tm else None
            hour_end = (bar.ts // 3600) * 3600 + 3600
            feats = None
            if detail is not None:
                hh = hourly[:h]
                v6 = sum(c.v for c in hh[-6:])
                v72 = sum(c.v for c in hh[-78:-6]) / 12 if len(hh) >= 78 else 0
                feats = {
                    "dip": 1 - fill / ref_high if ref_high else 0.0,
                    "dip_rel": (1 - fill / ref_high) / stats.median_drop if ref_high and stats.median_drop else 0.0,
                    "ret_1h": bar.c / recent[-13].c - 1 if len(recent) > 13 else 0.0,
                    "ret_24h": bar.c / recent[0].c - 1 if recent else 0.0,
                    "ret_7d": hh[-1].c / hh[-169].c - 1 if len(hh) > 169 and hh[-169].c else 0.0,
                    "vol_ratio": v6 / v72 if v72 else 1.0,
                    "hours_from_high": (bar.ts - ref_ts) / 3600 if ref_ts else 0.0,
                    "bounce": (bar.c / prev_low - 1) if entry == "dip" and prev_low else 0.0,
                    "median_drop": stats.median_drop, "median_rise": stats.median_rise,
                    "cycle_h": stats.avg_cycle_hours, "n_cycles": stats.n_cycles,
                    "liquidity": liq, "hour_utc": (bar.ts // 3600) % 24, "ts": bar.ts, "h": h,
                }
            pos = {"entry": fill, "stop": stop, "tp1": tp1, "tp2": tp2, "half": False, "realized": -fee, "f": feats,
                   "peak": fill, "trail": trail if trail is not None else trail_pct(stats.median_drop, p),
                   "time_at": bar.ts + 3600 * ts_h if ts_h else None, "hour_end": hour_end,
                   "checked": not (hour_cut and entry == "dip")}
            continue

        e = pos["entry"]
        closed = False
        # hour-close confirmation (dip entries): the hourly candle that contains the entry must
        # touch the zone with its body and close >= its body low * (1 + bounce)
        if not pos["checked"] and bar.ts + 300 >= pos["hour_end"]:
            pos["checked"] = True
            i = bisect.bisect_left([c.ts for c in hourly], pos["hour_end"] - 3600)
            hb = hourly[i] if i < len(hourly) and hourly[i].ts == pos["hour_end"] - 3600 else None
            if hb is not None:
                body_low = min(hb.o, hb.c)
                ok = body_low <= e / (1 + slip) * 1.0 and hb.c >= body_low * (1 + bounce)
                if not ok:
                    part = 0.5 if pos["half"] else 1.0
                    pos["realized"] += part * ((bar.c - e) / e - 2 * cost_side) - fee
                    out.append(pos["realized"])
                    if detail is not None and pos.get("f") is not None:
                        detail.append({**pos["f"], "ret": pos["realized"]})
                    pos, ref_high, blocked = None, bar.h, False
                    continue
        if bar.l <= pos["stop"]:
            px = min(pos["stop"], bar.o)
            part = 0.5 if pos["half"] else 1.0
            pos["realized"] += part * ((px - e) / e - 2 * cost_side) - fee
            closed = True
        elif exit == "fixed":
            # sell everything once a 5-min candle body reaches entry + tp (fill at the target)
            target = e * (1 + tp)
            if max(bar.o, bar.c) >= target:
                pos["realized"] += (target - e) / e - 2 * cost_side - fee
                closed = True
            elif pos["time_at"] and bar.ts + 300 >= pos["time_at"]:
                pos["realized"] += (bar.c - e) / e - 2 * cost_side - fee
                closed = True
        elif exit == "trail":
            pos["peak"] = max(pos["peak"], bar.c)
            # sell everything once the price is `trail` below its peak; never below the initial stop
            pos["stop"] = max(pos["stop"], pos["peak"] * (1 - pos["trail"]))
            if pos["time_at"] and bar.ts + 300 >= pos["time_at"]:
                pos["realized"] += (bar.c - e) / e - 2 * cost_side - fee
                closed = True
        elif not pos["half"]:
            if max(bar.o, bar.c) >= pos["tp1"]:
                pos["realized"] += 0.5 * ((pos["tp1"] - e) / e - 2 * cost_side) - fee
                pos["half"], pos["peak"] = True, pos["tp1"]
                pos["stop"] = trailing_stop(max(pos["stop"], e), e, pos["peak"], pos["tp2"], pos["trail"])
            elif pos["time_at"] and bar.ts + 300 >= pos["time_at"]:
                pos["realized"] += (bar.c - e) / e - 2 * cost_side - fee
                closed = True
        else:
            pos["peak"] = max(pos["peak"], max(bar.o, bar.c))
            pos["stop"] = trailing_stop(pos["stop"], e, pos["peak"], pos["tp2"], pos["trail"])
        if closed:
            out.append(pos["realized"])
            if detail is not None and pos.get("f") is not None:
                detail.append({**pos["f"], "ret": pos["realized"]})
            pos, ref_high, blocked, ref_ts = None, bar.h, False, bar.ts
    return out


TP_VARIANTS = [
    ("الحالي: نصف عند الهدف 1 (~20-30%) + وقف متحرك", {}),
    ("هدف ثابت 5%: بيع كامل", {"exit": "fixed", "tp": 0.05}),
    ("هدف ثابت 8%: بيع كامل", {"exit": "fixed", "tp": 0.08}),
    ("هدف ثابت 10%: بيع كامل", {"exit": "fixed", "tp": 0.10}),
    ("هدف ثابت 12%: بيع كامل", {"exit": "fixed", "tp": 0.12}),
    ("هدف 5% + وقف 10%", {"exit": "fixed", "tp": 0.05, "stop_pct": 0.10}),
    ("هدف 8% + وقف 10%", {"exit": "fixed", "tp": 0.08, "stop_pct": 0.10}),
    ("هدف 10% + وقف 12%", {"exit": "fixed", "tp": 0.10, "stop_pct": 0.12}),
    ("هدف 5% بلا وقف زمني", {"exit": "fixed", "tp": 0.05, "time_mult": 0}),
    ("هدف 8% بلا وقف زمني", {"exit": "fixed", "tp": 0.08, "time_mult": 0}),
]

VARIANTS = [
    ("الحالي: شراء بعد الهبوط، نصف عند الهدف 1 + وقف متحرك", {}),
    ("بعد الهبوط + قطع عند إغلاق الساعة إن لم تتأكد", {"hour_cut": True}),
    ("بعد الهبوط، وقف زمني ×3 (أطول)", {"time_mult": 4.5}),
    ("بعد الهبوط، بلا وقف زمني", {"time_mult": 0}),
    ("بعد الهبوط، بيع كامل بوقف متحرك 8%", {"exit": "trail", "trail": 0.08, "time_mult": 0}),
    ("بعد الهبوط، بيع كامل بوقف متحرك 12%", {"exit": "trail", "trail": 0.12, "time_mult": 0}),
    ("بعد الهبوط، بيع كامل بوقف متحرك 20%", {"exit": "trail", "trail": 0.20, "time_mult": 0}),
    ("كسر القمة: نصف عند الهدف 1 + وقف متحرك", {"entry": "breakout"}),
    ("كسر القمة، بيع كامل بوقف متحرك 8%", {"entry": "breakout", "exit": "trail", "trail": 0.08, "time_mult": 0}),
    ("كسر القمة، بيع كامل بوقف متحرك 12%", {"entry": "breakout", "exit": "trail", "trail": 0.12, "time_mult": 0}),
    ("كسر القمة، بيع كامل بوقف متحرك 20%", {"entry": "breakout", "exit": "trail", "trail": 0.20, "time_mult": 0}),
]


def _st(r: list[float]) -> dict:
    if not r:
        return {"n": 0}
    return {"n": len(r), "win": sum(1 for x in r if x > 0) / len(r) * 100, "avg": statistics.mean(r),
            "median": statistics.median(r), "total": sum(r)}


def variant_models(datasets: list[tuple], params: dict, pos_usd: float, fee_usd: float, bt_kw: dict,
                   min_days: float = 2.0, variants: list | None = None) -> dict:
    known = {f.name for f in fields(StrategyParams)}
    p = StrategyParams(**{k: v for k, v in params.items() if k in known})
    bounce = (bt_kw or {}).get("bounce_pct", 0.02)
    slip = (bt_kw or {}).get("entry_slip", 0.007)
    series = []
    for pool, hraw, fraw, liq in datasets:
        hourly = clean_candles([Candle(*c) for c in hraw])
        fine = sorted((Candle(*c) for c in fraw), key=lambda c: c.ts)
        if not fine or len(hourly) < WARMUP_H + 24 or (fine[-1].ts - fine[0].ts) / 86400 < min_days:
            continue
        series.append((split_of(pool), [c for c in hourly if c.ts < fine[-1].ts], fine, liq, {}))
    rows = []
    for name, kw in (variants or VARIANTS):
        per = {"A": [], "B": []}
        for side, hourly, fine, liq, cache in series:
            per[side] += [x * 100 for x in run_variant(hourly, fine, p, liq, pos_usd, fee_usd, bounce=bounce,
                                                       slip=slip, cache=cache, **kw)]
        rows.append({"name": name, "a": _st(per["A"]), "b": _st(per["B"]), "all": _st(per["A"] + per["B"])})
    return {"pools": len(series), "rows": rows}


def variant_models_tp(datasets, params, pos_usd, fee_usd, bt_kw):
    return variant_models(datasets, params, pos_usd, fee_usd, bt_kw, variants=TP_VARIANTS)


def format_variants(res: dict, title: str = "تجارب أفكار مختلفة على شموع 5 دقائق") -> str:
    L = [f"🧪 <b>{title}</b> ({res['pools']} مجمع، كل قرار عند إغلاق 5 دقائق، "
         "نفس العملات والفترة، A/B حسب المجمع)"]
    if not res["pools"]:
        return L[0] + "\nلا توجد بيانات كافية."
    for r in res["rows"]:
        a = r["all"]
        if not a["n"]:
            L.append(f"<b>{r['name']}</b>: لا صفقات")
            continue
        good = r["a"]["n"] and r["b"]["n"] and r["a"]["avg"] > 0 and r["b"]["avg"] > 0
        L.append(f"{'✅' if good else '•'} <b>{r['name']}</b>\n"
                 f"   {a['n']} صفقة · فوز {a['win']:.0f}% · متوسط {a['avg']:+.2f}% · وسيط {a['median']:+.1f}% · "
                 f"A {r['a'].get('avg', 0):+.2f}% ({r['a']['n']}) · B {r['b'].get('avg', 0):+.2f}% ({r['b']['n']})")
    L.append("✅ = رابحة في النصفين معاً. نعتمد فقط ما يبقى رابحاً بوضوح، ونعيد الفحص على بيانات أحدث قبل أي تطبيق.")
    return "\n".join(L)


# ---------------------------------------------------------------- what do winners have in common?
FACTORS = [
    ("dip", "عمق الهبوط من القمة"),
    ("dip_rel", "الهبوط مقارنة بالهبوط المعتاد للعملة"),
    ("ret_1h", "حركة السعر في الساعة قبل الشراء"),
    ("ret_24h", "حركة السعر في 24 ساعة قبل الشراء"),
    ("ret_7d", "اتجاه السعر في 7 أيام"),
    ("vol_ratio", "حجم التداول آخر 6 ساعات مقارنة بالمعتاد"),
    ("hours_from_high", "الساعات منذ القمة"),
    ("bounce", "قوة الارتداد عند الشراء"),
    ("median_drop", "حجم الموجة (الهبوط المعتاد)"),
    ("median_rise", "الصعود المعتاد"),
    ("cycle_h", "طول الدورة بالساعات"),
    ("n_cycles", "عدد الموجات المكتملة"),
    ("liquidity", "السيولة"),
    ("hour_utc", "ساعة الشراء (UTC)"),
]


def factor_analysis(datasets: list[tuple], params: dict, pos_usd: float, fee_usd: float, bt_kw: dict,
                    min_days: float = 2.0) -> dict:
    """Current strategy on the 5-min close model; for each entry factor, the average return of the
    lowest / middle / highest third (thresholds from all trades), separately on halves A and B."""
    known = {f.name for f in fields(StrategyParams)}
    p = StrategyParams(**{k: v for k, v in params.items() if k in known})
    bounce = (bt_kw or {}).get("bounce_pct", 0.02)
    slip = (bt_kw or {}).get("entry_slip", 0.007)
    trades = []
    for pool, hraw, fraw, liq in datasets:
        hourly = clean_candles([Candle(*c) for c in hraw])
        fine = sorted((Candle(*c) for c in fraw), key=lambda c: c.ts)
        if not fine or len(hourly) < WARMUP_H + 24 or (fine[-1].ts - fine[0].ts) / 86400 < min_days:
            continue
        det: list = []
        run_variant([c for c in hourly if c.ts < fine[-1].ts], fine, p, liq, pos_usd, fee_usd, bounce=bounce,
                    slip=slip, cache={}, detail=det)
        side = split_of(pool)
        trades += [{**d, "side": side} for d in det]
    rows = []
    for key, label in FACTORS:
        vals = sorted(t[key] for t in trades)
        if len(vals) < 30:
            continue
        lo, hi = vals[len(vals) // 3], vals[2 * len(vals) // 3]

        def bucket(t):
            return 0 if t[key] < lo else (2 if t[key] >= hi else 1)
        cell = {}
        for side in ("A", "B", "all"):
            for b in range(3):
                r = [t["ret"] * 100 for t in trades if bucket(t) == b and (side == "all" or t["side"] == side)]
                cell[(side, b)] = (statistics.mean(r) if r else None, len(r),
                                   sum(1 for x in r if x > 0) / len(r) * 100 if r else 0)
        # consistent if the best third is the same in A and B, and beats the worst third by >= 2 pts in both
        def best(side):
            xs = [(cell[(side, b)][0], b) for b in range(3) if cell[(side, b)][0] is not None]
            return max(xs)[1] if xs else None
        ba, bb = best("A"), best("B")
        spread = lambda side: (max(cell[(side, b)][0] for b in range(3) if cell[(side, b)][0] is not None)  # noqa: E731
                               - min(cell[(side, b)][0] for b in range(3) if cell[(side, b)][0] is not None))
        rows.append({"key": key, "label": label, "lo": lo, "hi": hi, "cell": cell,
                     "consistent": ba is not None and ba == bb and spread("A") >= 2 and spread("B") >= 2,
                     "best": ba})
    win = [t["ret"] for t in trades if t["ret"] > 0]
    lose = [t["ret"] for t in trades if t["ret"] <= 0]
    return {"n": len(trades), "rows": rows, "win_avg": statistics.mean(win) * 100 if win else 0,
            "lose_avg": statistics.mean(lose) * 100 if lose else 0, "wins": len(win)}


def _fmt_v(key: str, v: float) -> str:
    if key in ("dip", "ret_1h", "ret_24h", "ret_7d", "median_drop", "median_rise", "bounce"):
        return f"{v*100:+.0f}%" if key.startswith("ret") else f"{v*100:.0f}%"
    if key == "liquidity":
        return f"{v/1000:.0f}k$"
    if key in ("vol_ratio", "dip_rel"):
        return f"{v:.2f}×"
    return f"{v:.0f}"


def format_factors(res: dict) -> str:
    names = ["المنخفض", "المتوسط", "المرتفع"]
    L = [f"🔍 <b>ما الذي يميز الصفقات الرابحة؟</b> ({res['n']} صفقة من الاختبار الصادق على شموع 5 دقائق؛ "
         f"رابحة {res['wins']} بمتوسط {res['win_avg']:+.1f}% · خاسرة {res['n']-res['wins']} بمتوسط {res['lose_avg']:+.1f}%)",
         "لكل عامل: متوسط الصفقة في الثلث المنخفض / المتوسط / المرتفع، في النصف A ثم B. "
         "✅ = نفس الثلث هو الأفضل في النصفين بفارق ≥ 2 نقطة (نمط ثابت وليس صدفة)."]
    rows = sorted(res["rows"], key=lambda r: not r["consistent"])
    for r in rows:
        c = r["cell"]

        def trio(side):
            return " / ".join("-" if c[(side, b)][0] is None else f"{c[(side, b)][0]:+.1f}" for b in range(3))
        tag = "✅" if r["consistent"] else "•"
        L.append(f"{tag} <b>{r['label']}</b> (حدود الأثلاث {_fmt_v(r['key'], r['lo'])} و{_fmt_v(r['key'], r['hi'])})\n"
                 f"   A: {trio('A')} · B: {trio('B')}"
                 + (f" → الأفضل: الثلث {names[r['best']]}" if r["consistent"] else ""))
    L.append("ℹ️ تحليل فقط. العامل الثابت يصبح فلتر دخول مقترحاً نختبره على بيانات أحدث قبل أي تطبيق.")
    return "\n".join(L)


FILTER_VARIANTS = [
    ("الحالي (بلا فلتر)", {}),
    ("هبوط من القمة ≥ 25%", {"min_dip": 0.25}),
    ("هبوط من القمة ≥ 27%", {"min_dip": 0.27}),
    ("هبوط من القمة ≥ 30%", {"min_dip": 0.30}),
    ("موجات العملة ≥ 25%", {"min_wave": 0.25}),
    ("موجات العملة ≥ 27%", {"min_wave": 0.27}),
    ("هبوط ≥ 25% + موجات ≥ 25%", {"min_dip": 0.25, "min_wave": 0.25}),
    ("هبوط ≥ 27% + موجات ≥ 27%", {"min_dip": 0.27, "min_wave": 0.27}),
]


def filter_models(datasets: list[tuple], params: dict, pos_usd: float, fee_usd: float, bt_kw: dict,
                  min_days: float = 2.0, variants: list | None = None) -> dict:
    """Entry filters from /factors, judged by pool halves A/B AND by time (first vs second half
    of the period), since the thresholds were picked on this same data."""
    known = {f.name for f in fields(StrategyParams)}
    p = StrategyParams(**{k: v for k, v in params.items() if k in known})
    bounce = (bt_kw or {}).get("bounce_pct", 0.02)
    slip = (bt_kw or {}).get("entry_slip", 0.007)
    series = []
    for pool, hraw, fraw, liq in datasets:
        hourly = clean_candles([Candle(*c) for c in hraw])
        fine = sorted((Candle(*c) for c in fraw), key=lambda c: c.ts)
        if not fine or len(hourly) < WARMUP_H + 24 or (fine[-1].ts - fine[0].ts) / 86400 < min_days:
            continue
        series.append((split_of(pool), [c for c in hourly if c.ts < fine[-1].ts], fine, liq, {}))
    if not series:
        return {"pools": 0, "rows": [], "mid": 0}
    mid = statistics.median([c.ts for _, _, fine, _, _ in series for c in (fine[0], fine[-1])])
    rows = []
    for name, kw in (variants or FILTER_VARIANTS):
        tr = []
        for side, hourly, fine, liq, cache in series:
            det: list = []
            run_variant(hourly, fine, p, liq, pos_usd, fee_usd, bounce=bounce, slip=slip, cache=cache,
                        detail=det, **kw)
            tr += [(side, d["ts"], d["ret"] * 100) for d in det]
        rows.append({"name": name, "all": _st([r for _, _, r in tr]),
                     "a": _st([r for s_, _, r in tr if s_ == "A"]), "b": _st([r for s_, _, r in tr if s_ == "B"]),
                     "early": _st([r for _, t, r in tr if t < mid]), "late": _st([r for _, t, r in tr if t >= mid])})
    return {"pools": len(series), "rows": rows, "mid": mid}


def format_filters(res: dict, title: str = "فلاتر الدخول من تحليل العوامل") -> str:
    from datetime import datetime, timezone
    mid = datetime.fromtimestamp(res["mid"], tz=timezone.utc).strftime("%d/%m") if res.get("mid") else "?"
    L = [f"🧪 <b>{title}</b> ({res['pools']} مجمع، شموع 5 دقائق، الحكم بالنصفين A/B "
         f"وبالزمن: قبل {mid} / بعده)"]
    for r in res["rows"]:
        a = r["all"]
        if not a["n"]:
            L.append(f"• <b>{escape(r['name'])}</b>: لا صفقات")
            continue
        parts = [r["a"], r["b"], r["early"], r["late"]]
        good = all(x["n"] and x["avg"] > 0 for x in parts)
        L.append(f"{'✅' if good else '•'} <b>{escape(r['name'])}</b>\n"
                 f"   {a['n']} صفقة · فوز {a['win']:.0f}% · متوسط {a['avg']:+.2f}% · وسيط {a['median']:+.1f}%\n"
                 f"   A {r['a'].get('avg', 0):+.2f}% ({r['a']['n']}) · B {r['b'].get('avg', 0):+.2f}% ({r['b']['n']}) · "
                 f"قبل {r['early'].get('avg', 0):+.2f}% ({r['early']['n']}) · بعد {r['late'].get('avg', 0):+.2f}% ({r['late']['n']})")
    L.append("✅ = رابح في النصفين A وB وفي الفترتين معاً. الحدود اختيرت من نفس البيانات، فالتأكيد الحقيقي "
             "يأتي من الأيام القادمة.")
    return "\n".join(L)


BAND_VARIANTS = [
    ("الحالي: حد ثابت 25%", {}),
    ("حد ثابت 24%", {"wave_band": (0.24, 0.24)}),
    ("حد ثابت 22%", {"wave_band": (0.22, 0.22)}),
    ("حد ثابت 20%", {"wave_band": (0.20, 0.20)}),
    ("نطاق: دخول ≥ 25% وخروج < 23%", {"wave_band": (0.25, 0.23)}),
    ("نطاق: دخول ≥ 25% وخروج < 22%", {"wave_band": (0.25, 0.22)}),
    ("نطاق: دخول ≥ 25% وخروج < 20%", {"wave_band": (0.25, 0.20)}),
    ("نطاق: دخول ≥ 26% وخروج < 22%", {"wave_band": (0.26, 0.22)}),
]


def band_models(datasets: list[tuple], params: dict, pos_usd: float, fee_usd: float, bt_kw: dict,
                min_days: float = 2.0) -> dict:
    """Fixed wave-size threshold vs a band (enter at X, leave only below Y) on the 5-min close
    model, with the current 48 h crash filter; A/B by pool and early/late halves."""
    drop48 = (bt_kw or {}).get("max_drop_48h", 0.0)
    return filter_models(datasets, params, pos_usd, fee_usd, bt_kw, min_days,
                         [(n, {**kw, "max_drop_48h": drop48}) for n, kw in BAND_VARIANTS])
