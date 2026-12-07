"""Entry-signal study (research only, 2026-12-07 review; no effect on trading).

The current strategy (dip + bounce, waves >= 25%) runs on the honest 5-minute-close model; each
of its trades gets features from data the bot collected since 2026-11-29:

- order flow before the entry (pool_trades: net buy USD and buy share over 15 / 60 min), only
  for trades whose 60 min before the entry are covered by stored trades (no long gaps);
- smart-wallet buys in the 2 h before the entry (smart_wallets; wallets that trade the same set of
  our coins count as one entity). Caveat: Birdeye's 30-day PnL that defines "smart" overlaps the
  test period, so this is optimistic;
- holder change over 6 h / 24 h (holders table);
- market mood: median 24 h change of all our pools at the entry time;
- the coin itself: 48 h change and whether its last zigzag low is lower than the one before.

A gate keeps only the trades that pass it; it is judged against the same trades without the gate,
on pool halves A/B and on early/late halves of the period. Two rule variants are re-run instead
of filtered: no "wait for a new high" after a broken wave, and the time-stop length.
"""
import bisect
import statistics
from dataclasses import fields

from src.analysis.optimizer import split_of
from src.analysis.variants import WARMUP_H, _st, run_variant
from src.analysis.waves import clean_candles, zigzag
from src.data.models import Candle
from src.trading.strategy import StrategyParams

FLOW_MAX_GAP = 1800          # a 60-min window with a gap > 30 min between stored trades = not covered


def _flow(trades: list[tuple], tss: list[int], ts: int, window: int) -> tuple[float, float, float] | None:
    """(buy USD, sell USD, max gap) of the stored trades in [ts - window, ts]."""
    i, j = bisect.bisect_left(tss, ts - window), bisect.bisect_right(tss, ts)
    if not tss or tss[0] > ts - window or tss[-1] < ts:
        return None                                # collection had not started / stopped
    buy = sum(t[2] for t in trades[i:j] if t[1] == "buy")
    sell = sum(t[2] for t in trades[i:j] if t[1] == "sell")
    pts = [ts - window] + tss[i:j] + [ts]
    gap = max(b - a for a, b in zip(pts, pts[1:]))
    return buy, sell, gap


def _holders_at(series: list[tuple[int, int]], ts: int) -> int | None:
    if not series:
        return None
    k = bisect.bisect_right([s[0] for s in series], ts) - 1
    if k < 0 or ts - series[k][0] > 3 * 3600:
        return None
    return series[k][1]


def _market(series: list) -> dict[int, float]:
    """Median 24 h change of all pools at each 5-min timestamp."""
    by_ts: dict[int, list[float]] = {}
    for fine in series:
        idx = {c.ts: c.c for c in fine}
        for c in fine:
            prev = idx.get(c.ts - 86400)
            if prev:
                by_ts.setdefault(c.ts, []).append(c.c / prev - 1)
    return {t: statistics.median(v) for t, v in by_ts.items() if len(v) >= 5}


def _lower_low(hourly: list[Candle], pct: float) -> bool:
    piv, _ = zigzag(hourly, pct)
    lows = [p.price for p in piv if p.kind == "L"]
    return len(lows) >= 2 and lows[-1] < lows[-2]


GATES = [
    # (name, group, predicate on features or None when the feature is missing)
    ("صافي شراء موجب خلال 60 د", "flow", lambda f: None if f.get("net60") is None else f["net60"] > 0),
    ("صافي شراء موجب خلال 15 د", "flow", lambda f: None if f.get("net15") is None else f["net15"] > 0),
    ("حصة الشراء ≥ 50% خلال 60 د", "flow", lambda f: None if f.get("share60") is None else f["share60"] >= 0.5),
    ("حصة الشراء ≥ 55% خلال 60 د", "flow", lambda f: None if f.get("share60") is None else f["share60"] >= 0.55),
    ("محفظة ذكية اشترت خلال ساعتين", "smart", lambda f: None if f.get("smart_buys") is None else f["smart_buys"] >= 1),
    ("المحافظ الذكية لم تبع أكثر مما اشترت (ساعتين)", "smart",
     lambda f: None if f.get("smart_net") is None else f["smart_net"] >= 0),
    ("الملاك لم ينقصوا خلال 6 س", "holders", lambda f: None if f.get("hold6") is None else f["hold6"] >= 0),
    ("الملاك لم ينقصوا خلال 24 س", "holders", lambda f: None if f.get("hold24") is None else f["hold24"] >= 0),
    ("السوق (وسيط عملاتنا 24 س) ≥ ‎-5%", "market", lambda f: None if f.get("mkt24") is None else f["mkt24"] >= -0.05),
    ("السوق (وسيط عملاتنا 24 س) ≥ 0", "market", lambda f: None if f.get("mkt24") is None else f["mkt24"] >= 0),
    ("العملة لم تهبط > 40% خلال 48 س", "coin", lambda f: None if f.get("ret48") is None else f["ret48"] > -0.40),
    ("آخر قاع ليس أدنى من الذي قبله", "coin", lambda f: not f["lower_low"]),
]


def signal_study(datasets: list[tuple], params: dict, pos_usd: float, fee_usd: float, bt_kw: dict,
                 flows: dict, holders: dict, smart_entity: dict, min_days: float = 2.0) -> dict:
    """datasets: [(pool, mint, hourly_raw, fine_raw, liq)]; flows: pool -> [(ts, kind, usd, trader)];
    holders: mint -> [(ts, n)]; smart_entity: wallet -> entity id."""
    known = {f.name for f in fields(StrategyParams)}
    p = StrategyParams(**{k: v for k, v in params.items() if k in known})
    bounce = (bt_kw or {}).get("bounce_pct", 0.02)
    slip = (bt_kw or {}).get("entry_slip", 0.007)
    series = []
    for pool, mint, hraw, fraw, liq in datasets:
        hourly = clean_candles([Candle(*c) for c in hraw])
        fine = sorted((Candle(*c) for c in fraw), key=lambda c: c.ts)
        if not fine or len(hourly) < WARMUP_H + 24 or (fine[-1].ts - fine[0].ts) / 86400 < min_days:
            continue
        series.append({"pool": pool, "mint": mint, "side": split_of(pool), "liq": liq,
                       "hourly": [c for c in hourly if c.ts < fine[-1].ts], "fine": fine, "cache": {}})
    if not series:
        return {"pools": 0}
    mid = statistics.median([c.ts for s in series for c in (s["fine"][0], s["fine"][-1])])
    mkt = _market([s["fine"] for s in series])

    def run(**kw) -> list[dict]:
        out = []
        for s in series:
            det: list = []
            run_variant(s["hourly"], s["fine"], p, s["liq"], pos_usd, fee_usd, bounce=bounce, slip=slip,
                        cache=s["cache"], detail=det, **kw)
            out += [{**d, "side": s["side"], "s": s} for d in det]
        return out

    base = run()
    flow_from = min((t[0] for v in flows.values() for t in v), default=None)
    cov = {"trades": len(base), "flow_period": 0, "flow_ok": 0, "smart": 0, "holders": 0}
    for t in base:
        s, ts = t["s"], t["ts"]
        fine_idx = bisect.bisect_right([c.ts for c in s["fine"]], ts) - 1
        k48 = bisect.bisect_left([c.ts for c in s["fine"]], ts - 48 * 3600)
        f48 = s["fine"][k48] if k48 < len(s["fine"]) and abs(s["fine"][k48].ts - (ts - 48 * 3600)) <= 3600 else None
        t["ret48"] = s["fine"][fine_idx].c / f48.c - 1 if f48 and fine_idx >= 0 and f48.c else None
        t["mkt24"] = mkt.get(ts)
        t["lower_low"] = _lower_low(s["hourly"][:t["h"]], p.zigzag_pct)
        tr = flows.get(s["pool"]) or []
        if flow_from and ts >= flow_from:
            cov["flow_period"] += 1
        tss = [x[0] for x in tr]
        f60, f15 = _flow(tr, tss, ts, 3600), _flow(tr, tss, ts, 900)
        if f60 and f60[2] <= FLOW_MAX_GAP:
            cov["flow_ok"] += 1
            b, sl, _ = f60
            t["net60"], t["share60"] = b - sl, (b / (b + sl) if b + sl else None)
            t["net15"] = (f15[0] - f15[1]) if f15 else None
            i, j = bisect.bisect_left(tss, ts - 7200), bisect.bisect_right(tss, ts)
            ents_b, net = set(), 0.0
            for x in tr[i:j]:
                e = smart_entity.get(x[3])
                if e is None:
                    continue
                if x[1] == "buy":
                    ents_b.add(e)
                    net += x[2]
                else:
                    net -= x[2]
            t["smart_buys"], t["smart_net"] = len(ents_b), net
            if ents_b:
                cov["smart"] += 1
        hs = holders.get(s["mint"]) or []
        h0, h6, h24 = _holders_at(hs, ts), _holders_at(hs, ts - 6 * 3600), _holders_at(hs, ts - 24 * 3600)
        t["hold6"] = (h0 - h6) / h6 if h0 and h6 else None
        t["hold24"] = (h0 - h24) / h24 if h0 and h24 else None
        if t["hold6"] is not None:
            cov["holders"] += 1

    def split(tr):
        r = [(t["side"], t["ts"], t["ret"] * 100) for t in tr]
        return {"all": _st([x for _, _, x in r]), "a": _st([x for s_, _, x in r if s_ == "A"]),
                "b": _st([x for s_, _, x in r if s_ == "B"]),
                "early": _st([x for _, ts, x in r if ts < mid]), "late": _st([x for _, ts, x in r if ts >= mid])}

    gates = []
    for name, group, pred in GATES:
        have = [t for t in base if pred(t) is not None]
        keep = [t for t in have if pred(t)]
        drop = [t for t in have if not pred(t)]
        gates.append({"name": name, "group": group, "base": split(have), "keep": split(keep), "drop": split(drop)})

    rules = [{"name": "الحالي", "res": split(base)},
             {"name": "بلا «انتظر قمة جديدة» بعد كسر الوقف", "res": split(run(block_after_cancel=False))}]
    for m in (0.75, 1.0, 2.0, 3.0):
        rules.append({"name": f"وقف زمني ×{m:g} من الدورة (الحالي ×{p.time_stop_factor:g})",
                      "res": split(run(time_mult=m))})
    return {"pools": len(series), "mid": mid, "cov": cov, "gates": gates, "rules": rules,
            "flow_pools": sum(1 for s in series if flows.get(s["pool"]))}


def _cell(x: dict) -> str:
    return f"{x['avg']:+.2f}% ({x['n']})" if x.get("n") else "- (0)"


def clearly_better(g: dict, min_n: int = 8) -> bool:
    """Gate kept trades beat the same trades without the gate in A, B, early and late, and stay > 0."""
    for k in ("a", "b", "early", "late"):
        kp, bs = g["keep"][k], g["base"][k]
        if kp.get("n", 0) < min_n or kp["avg"] <= max(bs.get("avg", 0), 0):
            return False
    return True


def format_signals(res: dict) -> str:
    from datetime import datetime, timezone
    if not res.get("pools"):
        return "🧪 دراسة إشارات الدخول: لا بيانات كافية."
    mid = datetime.fromtimestamp(res["mid"], tz=timezone.utc).strftime("%d/%m")
    c = res["cov"]
    L = [f"🧪 <b>مراجعة 7/12: إشارات الدخول</b> (الاستراتيجية الحالية على شموع 5 دقائق بلا نظر للأمام، "
         f"{res['pools']} مجمع، الحكم بالنصفين A/B وبالزمن قبل/بعد {mid})",
         f"📦 التغطية: {c['trades']} صفقة · منها {c['flow_period']} بعد بدء جمع الصفقات · "
         f"{c['flow_ok']} لها بيانات تدفق كاملة قبل الدخول ({res['flow_pools']} مجمع) · "
         f"{c['smart']} فيها شراء محفظة ذكية · {c['holders']} لها بيانات ملاك",
         "", "<b>فلاتر الدخول</b> — متوسط الصفقة: مع الفلتر / بدونه (على نفس الصفقات) · A · B · قبل · بعد"]
    for g in res["gates"]:
        tag = "✅" if clearly_better(g) else "•"
        k, b, d = g["keep"], g["base"], g["drop"]
        L.append(f"{tag} <b>{g['name']}</b>\n"
                 f"   الكل {_cell(k['all'])} مقابل {_cell(b['all'])} · المستبعدة {_cell(d['all'])}\n"
                 f"   A {_cell(k['a'])} / {_cell(b['a'])} · B {_cell(k['b'])} / {_cell(b['b'])} · "
                 f"قبل {_cell(k['early'])} / {_cell(b['early'])} · بعد {_cell(k['late'])} / {_cell(b['late'])}")
    L += ["", "<b>تغييرات القواعد</b> (إعادة تشغيل كاملة) — الكل · A · B · قبل · بعد"]
    for r in res["rules"]:
        x = r["res"]
        L.append(f"• <b>{r['name']}</b>: {_cell(x['all'])} · فوز {x['all'].get('win', 0):.0f}% · "
                 f"A {_cell(x['a'])} · B {_cell(x['b'])} · قبل {_cell(x['early'])} · بعد {_cell(x['late'])}")
    L.append("✅ = أفضل من نفس الصفقات بلا فلتر في A وB وقبل وبعد (≥ 8 صفقات في كل جزء). "
             "بحث فقط، لا يتغير شيء في التداول دون موافقة عبدالله.")
    return "\n".join(L)
