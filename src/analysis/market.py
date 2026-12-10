"""Daily market reports (2026-11-30, Abdullah): the day's top 20 risers on Solana with their
numbers, age and the likely reason, and separately the opportunities the bot saw. Both are
stored (tables market_movers, bot_opportunities) to compare later what really moves with what
the bot picks. Research only: nothing here changes trading.

"Reason" is inferred from Jupiter's numbers (age, launchpad graduation, buy pressure, holders,
volume vs liquidity, social likes); it is a clue, not news.
"""
import time
from datetime import datetime, timezone
from html import escape

from src.bot.reasons import ar_reason

UNIVERSE = [(c, i) for c in ("toptrending", "toptraded", "toporganicscore") for i in ("24h", "6h")]
MOVER_MIN_LIQ = 20_000
MOVER_MIN_VOL = 50_000


def _n(x) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def _ts(s) -> float | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def extract(t: dict, now: float | None = None) -> dict | None:
    """The numbers we keep for one Jupiter Tokens V2 record."""
    now = now or time.time()
    mint = t.get("id")
    if not mint:
        return None
    s1, s6, s24 = (t.get(k) or {} for k in ("stats1h", "stats6h", "stats24h"))
    created = _ts((t.get("firstPool") or {}).get("createdAt") or t.get("createdAt"))
    grad = _ts(t.get("graduatedAt"))
    bv, sv = _n(s24.get("buyVolume")), _n(s24.get("sellVolume"))
    obv, osv = _n(s24.get("buyOrganicVolume")), _n(s24.get("sellOrganicVolume"))
    audit = t.get("audit") or {}
    top = audit.get("topHoldersPercentage")
    return {
        "mint": mint, "symbol": t.get("symbol") or "?", "name": t.get("name") or "",
        "price": _n(t.get("usdPrice")),
        "chg_24h": _n(s24.get("priceChange")), "chg_6h": _n(s6.get("priceChange")), "chg_1h": _n(s1.get("priceChange")),
        "mcap": _n(t.get("mcap")) or _n(t.get("fdv")), "liquidity": _n(t.get("liquidity")),
        "liq_chg_24h": _n(s24.get("liquidityChange")),
        "volume_24h": bv + sv, "buy_vol": bv, "sell_vol": sv,
        "buy_share": bv / (bv + sv) if bv + sv else None,
        "organic_share": (obv + osv) / (bv + sv) if bv + sv else None,
        "buys": int(_n(s24.get("numBuys"))), "sells": int(_n(s24.get("numSells"))),
        "traders": int(_n(s24.get("numTraders"))), "net_buyers": int(_n(s24.get("numNetBuyers"))),
        "holders": int(_n(t.get("holderCount"))), "holder_chg_24h": _n(s24.get("holderChange")),
        "age_days": (now - created) / 86400 if created else None,
        "created_at": created, "launchpad": t.get("launchpad") or "", "graduated_at": grad,
        "organic_score": _n(t.get("organicScore")), "verified": bool(t.get("isVerified")),
        "tags": list(t.get("tags") or []), "ct_likes": int(_n(t.get("ctLikes"))),
        "smart_ct_likes": int(_n(t.get("smartCtLikes"))),
        "top_holders_pct": _n(top) if top is not None else None,
        "twitter": bool(t.get("twitter")), "website": bool(t.get("website")),
    }


def reasons(m: dict, now: float | None = None) -> list[str]:
    """Likely drivers, from the numbers (Arabic, most telling first)."""
    now = now or time.time()
    out = []
    age = m.get("age_days")
    if age is not None and age < 1:
        out.append(f"عملة جديدة (عمرها {age*24:.0f} ساعة)")
    if m.get("graduated_at") and now - m["graduated_at"] < 86400:
        out.append(f"تخرّجت من {m.get('launchpad') or 'منصة الإطلاق'} خلال آخر 24 ساعة")
    if age is not None and age >= 7 and m["chg_24h"] >= 50:
        out.append(f"عملة قديمة ({age:.0f} يوم) عادت للحركة")
    if m["liquidity"] and m["volume_24h"] / m["liquidity"] >= 20:
        out.append(f"حجم تداول ضخم: {m['volume_24h']/m['liquidity']:.0f}× السيولة")
    if m.get("buy_share") is not None and m["buy_share"] >= 0.55:
        out.append(f"ضغط شراء: {m['buy_share']*100:.0f}% من الحجم شراء")
    if m["holder_chg_24h"] >= 20:
        out.append(f"الملاك +{m['holder_chg_24h']:.0f}% خلال 24 ساعة")
    if m["liq_chg_24h"] >= 50:
        out.append(f"السيولة +{m['liq_chg_24h']:.0f}%")
    if m["smart_ct_likes"] or m["ct_likes"] >= 50:
        out.append(f"اهتمام على X: {m['ct_likes']} إعجاب ({m['smart_ct_likes']} من حسابات مؤثرة)")
    if m["chg_24h"] > 0 and m["chg_1h"] >= 0.5 * m["chg_24h"] and m["chg_1h"] >= 20:
        out.append(f"معظم الارتفاع في آخر ساعة (+{m['chg_1h']:.0f}%)")
    return out or ["لا مؤشر واضح في الأرقام (قد يكون خبراً أو حملة خارج السلسلة)"]


def pick_movers(records: list[dict], n: int = 20, now: float | None = None, min_age_days: float = 0.0) -> list[dict]:
    from src.analysis.scanner import EXCLUDED_MINTS, EXCLUDED_SYMBOLS, QUOTE_SYMBOLS  # noqa: F401
    seen, out = set(), []
    for t in records:
        m = extract(t, now)
        if not m or m["mint"] in seen:
            continue
        seen.add(m["mint"])
        sym = m["symbol"].upper()
        if m["mint"] in EXCLUDED_MINTS or sym in QUOTE_SYMBOLS or sym in EXCLUDED_SYMBOLS or "USD" in sym:
            continue
        if m["liquidity"] < MOVER_MIN_LIQ or m["volume_24h"] < MOVER_MIN_VOL:
            continue
        if min_age_days and (m.get("age_days") is None or m["age_days"] < min_age_days):
            continue
        m["record"] = t
        out.append(m)
    out.sort(key=lambda m: -m["chg_24h"])
    return out[:n]


def _usd(x: float) -> str:
    x = x or 0
    if x >= 1e6:
        return f"{x/1e6:.1f}M$"
    if x >= 1e3:
        return f"{x/1e3:.0f}k$"
    return f"{x:.0f}$"


def _age(d) -> str:
    if d is None:
        return "?"
    return f"{d*24:.0f} ساعة" if d < 1 else f"{d:.0f} يوم"


def _mover_lines(movers: list[dict]) -> list[str]:
    L = []
    for i, m in enumerate(movers, 1):
        bs = f"{m['buy_share']*100:.0f}%" if m.get("buy_share") is not None else "-"
        org = f" · عضوي {m['organic_share']*100:.0f}%" if m.get("organic_share") is not None else ""
        L.append(f"\n{i}. <b>{escape(m['symbol'])}</b> {m['chg_24h']:+.0f}% (6س {m['chg_6h']:+.0f}% · 1س {m['chg_1h']:+.0f}%)"
                 f" · العمر {_age(m.get('age_days'))}\n"
                 f"   قيمة {_usd(m['mcap'])} · سيولة {_usd(m['liquidity'])} · حجم {_usd(m['volume_24h'])} · "
                 f"شراء {bs}{org} · متداولون {m['traders']} · ملاك {m['holders']} ({m['holder_chg_24h']:+.0f}%)\n"
                 f"   🔎 {escape(' · '.join(m['reasons']))}\n"
                 f"   🤖 {escape(m['bot_status'])}")
    return L


def format_movers(movers: list[dict], summary: dict, old: list[dict] | None = None) -> str:
    L = [f"🚀 <b>أعلى {len(movers)} عملة ارتفاعاً (24 ساعة)</b> — من قوائم Jupiter الأكثر تداولاً/رواجاً، "
         f"سيولة ≥ {_usd(MOVER_MIN_LIQ)} وحجم ≥ {_usd(MOVER_MIN_VOL)}"]
    L += _mover_lines(movers)
    L.append(f"\n📌 الخلاصة: أعمار أقل من يوم {summary['young']} · أقل من 7 أيام {summary['lt7']} · "
             f"7 أيام فأكثر {summary['old']} · في قائمة مراقبة البوت {summary['watched']} · تداولها البوت {summary['traded']}")
    if old is not None:
        L.append(f"\n\n🌊 <b>سوقنا: أعلى {len(old)} عملة عمرها 7 أيام فأكثر</b>")
        L += _mover_lines(old) if old else ["لا توجد."]
    L.append("\nℹ️ السبب مستنتج من الأرقام وليس من الأخبار. «عضوي» = حصة الحجم من محافظ يعتبرها Jupiter "
             "حقيقية (نعاير معناها من البيانات المخزنة). البيانات محفوظة للتحليل لاحقاً.")
    return "\n".join(L)


def _traded_txt(n: int, pnl: float) -> str:
    """n = buys in the last 24 h; a position bought earlier and closed today has n = 0."""
    if n:
        return f"تداولها: {n} صفقة · {pnl:+.2f}$"
    return f"أُغلقت صفقة فُتحت قبل 24 ساعة · {pnl:+.2f}$"


def format_opportunities(opps: list[dict], summary: dict) -> str:
    L = [f"🎯 <b>فرص البوت في آخر 24 ساعة</b> ({len(opps)} عملة قبلها المسح)"]
    if not opps:
        L.append("لم يقبل المسح أي عملة.")
    for o in opps:
        st, bt = o.get("stats") or {}, o.get("bt") or {}
        traded = _traded_txt(o["trades"], o["pnl"]) if (o["trades"] or o["pnl"]) else "لم يدخلها"
        L.append(f"\n• <b>{escape(o['symbol'])}</b> تقييم {o['score']:.0f} · العمر {_age(o.get('age_days'))} · "
                 f"سيولة {_usd(o.get('liquidity'))} · حجم {_usd(o.get('volume_24h'))}\n"
                 f"   موجات {st.get('n_cycles', '?')} · دورة ~{_n(st.get('avg_cycle_hours')):.0f}س · "
                 f"هبوط {_n(st.get('median_drop'))*100:.0f}% / صعود {_n(st.get('median_rise'))*100:.0f}% · "
                 f"اختبار {bt.get('trades', '?')} صفقة {_n(bt.get('total_return_pct')):+.0f}%\n"
                 f"   السعر 24س {o.get('chg_24h', 0):+.0f}% · شراء {o['buy_share_txt']} · "
                 f"ملاك {o.get('holder_chg_24h', 0):+.0f}% · {traded}"
                 + (" · 🚀 ضمن أعلى 20" if o.get("in_movers") else ""))
    L.append(f"\n📌 الخلاصة: {summary['traded']} من {len(opps)} تداولها البوت · صافي {summary['pnl']:+.2f}$ · "
             f"{summary['in_movers']} منها ضمن أعلى 20 ارتفاعاً · متوسط تغيّر السعر {summary['avg_chg']:+.1f}%")
    return "\n".join(L)


class MarketReporter:
    def __init__(self, db, jupiter, state, settings):
        self.db, self.jupiter, self.state, self.s = db, jupiter, state, settings

    async def _bot_status(self, m: dict, watch: dict, held: set, trades: dict, analyses: dict) -> str:
        from src.analysis.scanner import prefilter_tokens
        from src.data.jupiter import parse_token
        mint = m["mint"]
        parts = []
        if mint in trades:
            parts.append(_traded_txt(*trades[mint]))
        if mint in held:
            parts.append("لدينا مركز مفتوح")
        if mint in watch:
            parts.append("في قائمة المراقبة" + (f" — {await self._why_not(mint, watch[mint])}"
                                                if mint not in trades and mint not in held else ""))
        if parts:
            return " · ".join(parts)
        a = analyses.get(mint)
        if a:
            why = (a.get("stats") or {}).get("reasons") or []
            if a.get("plan") and not why:
                return f"قبلها المسح (تقييم {a.get('score') or 0:.0f}) لكنها خرجت من المراقبة"
            txt = "، ".join(ar_reason(r) for r in why[:2]) if why else f"تقييم {a.get('score') or 0:.0f}"
            return f"حللها البوت ورفضها: {txt}"
        d = (getattr(self, "_dropped", None) or {}).get(mint)
        if d:
            why = {"no supported pool": "لا توجد لها حزمة سيولة مدعومة لجلب الشموع",
                   "analysis limit": "تجاوزت حد التحليل في المسح"}.get(d.get("why"), ar_reason(d.get("why", "")))
            return "تجتاز الفلاتر الأولية لكن المسح استبعدها: " + why
        p = parse_token(m["record"])
        if p:
            _, rej = prefilter_tokens([p], self.s)
            if rej:
                return "استبعدها المسح قبل التحليل: " + ar_reason(next(iter(rej)))
        return "تجتاز الفلاتر لكن المسح لم يحللها (لم تظهر في قوائمه أو تجاوزت حد التحليل)"

    async def _why_not(self, mint: str, item: dict) -> str:
        """Why a watched coin was not bought in the last 24 h (from the 1-min Jupiter prices).
        The buy level moves up with every new high, so each price is compared with the level in
        force at that moment (running high x (1 - usual drop)), not with today's level."""
        entry, stop, ref = _n(item.get("entry")), _n(item.get("stop")), _n(item.get("ref_high"))
        prices = await self.db.jup_series(mint, int(time.time() - 86400)) if hasattr(self.db, "jup_series") else []
        if not entry or not prices:
            return "لم يُشترَ (لا توجد أسعار كافية لمعرفة السبب)"
        ratio = entry / ref if ref else None            # entry = ref_high * ratio
        stop_ratio = stop / entry if stop else None
        hi, closest, touched, broke = 0.0, None, False, False
        for _, px in prices:
            hi = max(hi, px)
            lvl = hi * ratio if ratio else entry
            gap = px / lvl - 1
            closest = gap if closest is None else min(closest, gap)
            if px <= lvl:
                touched = True
                if stop_ratio and px <= lvl * stop_ratio:
                    broke = True
        if not touched:
            return (f"لم يهبط لمستوى الشراء في وقته (أقرب اقتراب {closest * 100:+.0f}% فوقه): "
                    "تراجعاته أصغر من هبوطه المعتاد")
        sh = (item.get("shadow") or {}).get("why")
        if broke:
            return "هبط تحت الوقف فاعتُبرت الموجة مكسورة (ينتظر قمة جديدة)"
        if sh and sh != "ok":
            return f"وصل لمستوى الشراء لكن اختبار الظل منع الدخول ({sh})"
        return "وصل لمستوى الشراء لكن لم يتأكد الارتداد 2% (أو ارتد بسرعة فوق المستوى بأكثر من 5%)"

    async def _context(self):
        from datetime import timedelta
        since = datetime.now(timezone.utc) - timedelta(hours=24)
        watch = await self.state.get_watchlist()
        held = set(await self.state.held_mints())
        trades: dict[str, list] = {}
        for t in await self.db.trades_since(since):
            side = str(t.get("side") or "").upper()
            if side == "SELL" and t.get("mode") in ("paper", "live"):
                c = trades.setdefault(t["mint"], [0, 0.0])
                c[1] += _n(t.get("pnl_usd"))
            if side == "BUY" and t.get("mode") in ("paper", "live"):
                trades.setdefault(t["mint"], [0, 0.0])[0] += 1
        try:
            import json
            self._dropped = json.loads(await self.state.get_meta("scan_dropped") or "{}")
        except Exception:
            self._dropped = {}
        analyses = {}
        for a in await self.db.analyses_since(datetime.now(timezone.utc) - timedelta(hours=48)):
            analyses[a["mint"]] = a            # latest wins (ordered by time)
        return watch, held, {k: tuple(v) for k, v in trades.items()}, analyses, since

    async def run(self) -> tuple[str, str]:
        now = time.time()
        day = datetime.now(timezone.utc).date()
        records = []
        for cat, iv in UNIVERSE:
            try:
                records += await self.jupiter.top_tokens_raw(cat, iv, 100)
            except Exception:
                continue
        movers = pick_movers(records, 20, now)
        old = pick_movers(records, 10, now, min_age_days=7)
        watch, held, trades, analyses, since = await self._context()
        for m in movers + old:
            if "reasons" not in m:
                m["reasons"] = reasons(m, now)
                m["bot_status"] = await self._bot_status(m, watch, held, trades, analyses)
        top_mints, old_mints = {m["mint"] for m in movers}, {m["mint"] for m in old}
        for m in movers + old:
            m["in_top20"], m["in_old10"] = m["mint"] in top_mints, m["mint"] in old_mints
        mover_mints = {m["mint"] for m in movers}
        summary = {"young": sum(1 for m in movers if (m.get("age_days") or 0) < 1),
                   "lt7": sum(1 for m in movers if (m.get("age_days") or 0) < 7),
                   "old": sum(1 for m in movers if (m.get("age_days") or 0) >= 7),
                   "watched": sum(1 for m in movers if m["mint"] in watch),
                   "traded": sum(1 for m in movers if m["mint"] in trades)}
        seen = set()
        await self.db.save_movers(day, [m for m in movers + old if not (m["mint"] in seen or seen.add(m["mint"]))])

        # opportunities: coins the scan accepted in the last 24 h (+ the current watchlist)
        acc = {}
        for a in analyses.values():
            st = a.get("stats") or {}
            ok = (not st["reasons"]) if "reasons" in st else (a["mint"] in watch)   # older rows: no reasons stored
            if a.get("plan") and ok and a["scanned_at"] >= since:
                acc[a["mint"]] = a
        for mint, it in watch.items():
            if mint not in acc and mint in analyses:
                acc[mint] = analyses[mint]
        info = {t.get("id"): t for t in (await self.jupiter.token_info_raw(list(acc)) if acc else [])}
        opps = []
        for mint, a in acc.items():
            m = extract(info[mint], now) if mint in info else {}
            n, pnl = trades.get(mint, (0, 0.0))
            bs = (m or {}).get("buy_share")
            opps.append({"mint": mint, "symbol": a.get("symbol") or (m or {}).get("symbol") or "?",
                         "score": _n(a.get("score")), "stats": {k: v for k, v in (a.get("stats") or {}).items()
                                                               if k not in ("drops", "rises")},
                         "bt": a.get("backtest") or {}, "age_days": (m or {}).get("age_days"),
                         "liquidity": (m or {}).get("liquidity"), "volume_24h": (m or {}).get("volume_24h"),
                         "chg_24h": (m or {}).get("chg_24h", 0.0), "holder_chg_24h": (m or {}).get("holder_chg_24h", 0.0),
                         "buy_share": bs, "buy_share_txt": f"{bs*100:.0f}%" if bs is not None else "-",
                         "trades": n, "pnl": pnl, "in_movers": mint in mover_mints, "market": m})
        opps.sort(key=lambda o: -o["score"])
        osum = {"traded": sum(1 for o in opps if o["trades"] or o["pnl"]), "pnl": sum(o["pnl"] for o in opps),
                "in_movers": sum(1 for o in opps if o["in_movers"]),
                "avg_chg": (sum(o["chg_24h"] for o in opps) / len(opps)) if opps else 0.0}
        await self.db.save_opportunities(day, opps)
        return format_movers(movers, summary, old), format_opportunities(opps, osum)
