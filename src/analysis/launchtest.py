"""Launch back-test (research only, 2026-12-15): what would sniping the launches we recorded have
given, with honest costs? Each launch in table launches has its first-sight snapshot (+ raw Jupiter
record) and Jupiter prices every ~5 min for up to 3 days (jup_prices).

Entry = first Jupiter price within 10 min of first sight (the list price can be absurd), if it is
within 25% of the list price. Exits replayed on the 5-minute prices: stop below entry, trailing
stop below the peak (sell everything), optional half at a target, time stop. A coin whose prices
stop for > 2 h before 3 days counts as dead (-90%). Costs: COST per side (slippage + fees).
5-minute prices are coarse: stops can fill later/worse than live, peaks are missed between points.
Judged on mint-hash halves A/B and on early/late halves (rules picked on this data are fitted)."""
import hashlib
import statistics


def _half(mint: str) -> str:
    return "A" if int(hashlib.md5(mint.encode()).hexdigest(), 16) % 2 == 0 else "B"


def features(row: dict) -> dict:
    rec = row.get("data") or {}
    audit = rec.get("audit") or {}
    s1 = rec.get("stats1h") or {}
    top = audit.get("topHoldersPercentage")
    return {
        "liq": row.get("liq0") or 0, "mcap": row.get("mcap0") or 0, "age_h": (row.get("age_days") or 0) * 24,
        "buy_share": row.get("buy_share0"), "holders": row.get("holders0") or 0,
        "organic": row.get("organic_share0"), "chg1h": row.get("chg1h_0"), "chg24h": row.get("chg24h_0"),
        "top10": float(top) if top is not None else None, "sus": bool(audit.get("isSus")),
        "auth_off": bool(audit.get("mintAuthorityDisabled")) and bool(audit.get("freezeAuthorityDisabled")),
        "hold_chg1h": s1.get("holderChange"), "launchpad": row.get("launchpad") or "",
    }


def simulate(prices: list[tuple[int, float]], t0: int, *, stop: float, trail: float | None,
             max_h: float, tp: float | None = None, cost: float = 0.03,
             delay_min: float = 0, confirm: float | None = None) -> tuple[float, str] | None:
    """Return (net return, exit reason) or None when there is no usable entry."""
    pts = [p for p in prices if p[0] >= t0]
    if not pts:
        return None
    k = 0
    if delay_min:                                  # enter at the first price after a delay
        while k < len(pts) and pts[k][0] < t0 + delay_min * 60:
            k += 1
    if confirm is not None:                        # enter only once the price is confirm% above first
        base = pts[0][1]
        while k < len(pts) and pts[k][1] < base * (1 + confirm):
            if pts[k][0] > t0 + 3600:
                return None                        # no confirmation within an hour: no trade
            k += 1
    if k >= len(pts) or pts[k][0] - t0 > 3600 + delay_min * 60:
        return None
    entry_t, entry = pts[k]
    peak, half_done, realised, last_t = entry, False, 0.0, entry_t
    for t, px in pts[k + 1:]:
        if t - last_t > 2 * 3600 and t < entry_t + 3 * 86400 - 3600:
            return _net(realised, half_done, -0.9, cost), "dead"
        last_t = t
        r = px / entry - 1
        peak = max(peak, px)
        if tp is not None and not half_done and r >= tp:
            realised, half_done = 0.5 * r, True
            continue
        stop_px = entry * (1 - stop)
        if trail is not None:
            stop_px = max(stop_px, peak * (1 - trail))
        if half_done:
            stop_px = max(stop_px, entry)
        if px <= stop_px:
            return _net(realised, half_done, r, cost), "stop" if peak <= entry * 1.02 else "trail"
        if t - entry_t >= max_h * 3600:
            return _net(realised, half_done, r, cost), "time"
    if last_t < entry_t + 3 * 86400 - 3 * 3600 and last_t < entry_t + max_h * 3600:
        return _net(realised, half_done, -0.9, cost), "dead"
    r = pts[-1][1] / entry - 1
    return _net(realised, half_done, r, cost), "end"


def _net(realised: float, half_done: bool, r: float, cost: float) -> float:
    gross = realised + (0.5 if half_done else 1.0) * r
    return (1 - cost) * (1 + gross) * (1 - cost) - 1 if gross > -1 else -1.0


EXITS = [
    ("الحالي: وقف 25% · متحرك 20% · 24 س", dict(stop=0.25, trail=0.20, max_h=24)),
    ("متحرك 30%", dict(stop=0.25, trail=0.30, max_h=24)),
    ("متحرك 40%", dict(stop=0.30, trail=0.40, max_h=24)),
    ("نصف عند +100% ثم متحرك 30%", dict(stop=0.25, trail=0.30, max_h=24, tp=1.0)),
    ("نصف عند +50% ثم متحرك 25%", dict(stop=0.25, trail=0.25, max_h=24, tp=0.5)),
    ("وقف 25% · متحرك 20% · 6 س", dict(stop=0.25, trail=0.20, max_h=6)),
    ("وقف 15% · متحرك 15% · 24 س", dict(stop=0.15, trail=0.15, max_h=24)),
    ("دخول بعد تأكيد +20% خلال ساعة · متحرك 25%", dict(stop=0.25, trail=0.25, max_h=24, confirm=0.20)),
    ("دخول بعد 15 دقيقة · متحرك 20%", dict(stop=0.25, trail=0.20, max_h=24, delay_min=15)),
]

FILTERS = [
    ("كل الإطلاقات", lambda f: True),
    ("فلاتر القناص (أمان + شراء 55-85% + قيمة ≤ 100× السيولة)",
     lambda f: f["auth_off"] and not f["sus"] and (f["top10"] is None or f["top10"] <= 35)
     and f["buy_share"] is not None and 0.55 <= f["buy_share"] <= 0.85
     and (not f["liq"] or f["mcap"] / f["liq"] <= 100)),
    ("أمان فقط (سلطات مغلقة، غير مشبوهة، كبار ≤ 35%)",
     lambda f: f["auth_off"] and not f["sus"] and (f["top10"] is None or f["top10"] <= 35)),
    ("أمان + سيولة ≥ 40k$", lambda f: f["auth_off"] and not f["sus"] and f["liq"] >= 40_000),
    ("أمان + عمر ≥ 6 ساعات", lambda f: f["auth_off"] and not f["sus"] and f["age_h"] >= 6),
    ("أمان + ملاك متزايدون (ساعة)", lambda f: f["auth_off"] and not f["sus"] and (f["hold_chg1h"] or 0) > 0),
]


def _stats(rets: list[float]) -> dict:
    if not rets:
        return {"n": 0}
    return {"n": len(rets), "avg": statistics.mean(rets) * 100, "med": statistics.median(rets) * 100,
            "win": sum(r > 0 for r in rets) / len(rets) * 100, "best": max(rets) * 100,
            "x2": sum(r >= 1 for r in rets)}


def launch_study(launches: list[dict], prices: dict[str, list], cost: float = 0.03) -> dict:
    rows = []
    for L in launches:
        p = prices.get(L["mint"]) or []
        first = next((px for ts, px in p if L["first_seen"] <= ts <= L["first_seen"] + 600), None)
        if not first or not L.get("price0") or abs(first / L["price0"] - 1) > 0.25:
            continue
        rows.append((L, features(L), p))
    if not rows:
        return {"n": 0}
    mid = statistics.median(L["first_seen"] for L, _, _ in rows)
    out = []
    for fname, flt in FILTERS:
        sel = [(L, f, p) for L, f, p in rows if flt(f)]
        for ename, kw in EXITS:
            res = []
            for L, f, p in sel:
                r = simulate(p, L["first_seen"], cost=cost, **kw)
                if r:
                    res.append((L, r[0], r[1]))
            rets = [r for _, r, _ in res]
            out.append({"filter": fname, "exit": ename, "all": _stats(rets),
                        "a": _stats([r for L, r, _ in res if _half(L["mint"]) == "A"]),
                        "b": _stats([r for L, r, _ in res if _half(L["mint"]) == "B"]),
                        "early": _stats([r for L, r, _ in res if L["first_seen"] < mid]),
                        "late": _stats([r for L, r, _ in res if L["first_seen"] >= mid]),
                        "reasons": {k: sum(1 for _, _, why in res if why == k)
                                    for k in ("stop", "trail", "time", "dead", "end")}})
    return {"n": len(rows), "skipped": len(launches) - len(rows), "mid": mid, "cost": cost, "rows": out,
            "span_days": (max(L["first_seen"] for L, _, _ in rows) - min(L["first_seen"] for L, _, _ in rows)) / 86400}


def consistent(r: dict, min_n: int = 8) -> bool:
    return all(r[k].get("n", 0) >= min_n and r[k]["avg"] > 0 for k in ("a", "b", "early", "late"))


def format_launch_study(res: dict, top: int = 14) -> str:
    if not res.get("n"):
        return "🧪 اختبار القنص: لا بيانات كافية."
    L = [f"🧪 <b>اختبار القنص على الإطلاقات المسجلة</b> ({res['n']} إطلاق خلال {res['span_days']:.0f} يوماً، "
         f"تكلفة {res['cost']*100:.0f}% لكل جانب، أسعار كل 5 دقائق)",
         "متوسط · وسيط · فوز · تضاعفت · A · B · قبل · بعد"]
    rows = sorted(res["rows"], key=lambda r: -min(r[k].get("avg", -999) if r[k].get("n", 0) >= 8 else -999
                                                  for k in ("a", "b", "early", "late")))
    for r in rows[:top]:
        a = r["all"]
        if not a.get("n"):
            continue
        cell = lambda x: f"{x['avg']:+.0f}%({x['n']})" if x.get("n") else "-"
        L.append(f"{'✅' if consistent(r) else '•'} <b>{r['filter']}</b> | {r['exit']}\n"
                 f"   {a['n']} صفقة · {a['avg']:+.1f}% · وسيط {a['med']:+.0f}% · فوز {a['win']:.0f}% · "
                 f"تضاعفت {a['x2']} · A {cell(r['a'])} · B {cell(r['b'])} · قبل {cell(r['early'])} · "
                 f"بعد {cell(r['late'])}")
    L.append("✅ = موجب في A وB وقبل وبعد (≥ 8 صفقات لكل جزء). القواعد مختارة من نفس البيانات.")
    return "\n".join(L)
