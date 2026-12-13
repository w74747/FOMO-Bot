"""New-launch tracker (research, 2026-11-30, Abdullah: "don't miss the +2000% launches").

New pump.fun graduates cannot be judged with the wave back-test (no history), and most of them
collapse. Before risking anything we MEASURE them: every LAUNCH_EVERY_MIN the bot records new
coins (< 2 days old) that already pass a liquidity/volume floor, with their numbers when first
seen, and then follows their Jupiter price every LAUNCH_PRICE_EVERY_MIN for LAUNCH_TRACK_DAYS
(table launches + jup_prices). The daily report shows what buying at first sight would have
given after 1 h / 6 h / 24 h. Later, simple rules (e.g. only with buy pressure / holder growth /
graduation age) are tested on this data. No trading.
"""
import statistics
import time
from html import escape

from loguru import logger

from src.analysis.market import _age, _usd, extract

SOURCES = [("toptrending", "1h"), ("toptraded", "1h"), ("toporganicscore", "1h"), ("toptrending", "6h")]
MAX_AGE_DAYS = 2.0
MIN_LIQ = 20_000
MIN_VOL = 50_000


def is_launch(m: dict) -> bool:
    return (m.get("age_days") is not None and m["age_days"] < MAX_AGE_DAYS
            and m["liquidity"] >= MIN_LIQ and m["volume_24h"] >= MIN_VOL)


def outcome_stats(rows: list[dict]) -> dict:
    """rows: [{price0, p1h, p6h, p24h, peak24h}] -> returns at each horizon (fractions)."""
    out = {}
    for k in ("p1h", "p6h", "p24h"):
        r = [x[k] / x["price0"] - 1 for x in rows if x.get(k) and x.get("price0")]
        if r:
            out[k] = {"n": len(r), "median": statistics.median(r), "mean": statistics.mean(r),
                      "up50": sum(1 for v in r if v >= 0.5) / len(r), "down50": sum(1 for v in r if v <= -0.5) / len(r)}
    out["no_price_24h"] = sum(1 for x in rows if not x.get("p24h"))   # dead/unpriced: not in the returns above
    pk = [x["peak24h"] / x["price0"] - 1 for x in rows if x.get("peak24h") and x.get("price0")]
    if pk:
        out["peak"] = {"n": len(pk), "median": statistics.median(pk), "x2": sum(1 for v in pk if v >= 1) / len(pk)}
    return out


def format_launches(new_today: list[dict], st: dict, n_followed: int) -> str:
    L = [f"🧪 <b>الإطلاقات الجديدة (تجربة قياس، بلا تداول)</b>: رُصدت {len(new_today)} عملة جديدة في 24 ساعة "
         f"(عمرها &lt; يومين، سيولة ≥ {_usd(MIN_LIQ)}، حجم ≥ {_usd(MIN_VOL)})"]
    for m in sorted(new_today, key=lambda m: -(m.get("chg_24h") or 0))[:8]:
        bs = f"{m['buy_share']*100:.0f}%" if m.get("buy_share") is not None else "-"
        L.append(f"• <b>{escape(m['symbol'])}</b> العمر عند الرصد {_age(m.get('age_days'))} · قيمة {_usd(m['mcap'])} · "
                 f"سيولة {_usd(m['liquidity'])} · شراء {bs} · ملاك {m['holders']}")
    names = {"p1h": "بعد ساعة", "p6h": "بعد 6 ساعات", "p24h": "بعد 24 ساعة"}
    if st and any(k in st for k in names):
        L.append(f"\n📏 <b>لو اشترينا لحظة الرصد</b> ({n_followed} عملة رُصدت قبل 24-48 ساعة):")
        for k, label in names.items():
            if k in st:
                x = st[k]
                L.append(f"• {label}: الوسيط {x['median']*100:+.0f}% · المتوسط {x['mean']*100:+.0f}% · "
                         f"ربح ≥50% {x['up50']*100:.0f}% منها · خسارة ≥50% {x['down50']*100:.0f}% منها")
        if st.get("no_price_24h"):
            L.append(f"• ⚠️ {st['no_price_24h']} عملة بلا سعر بعد 24 ساعة (غالباً انهارت أو سُحبت سيولتها): "
                     "النتائج أعلاه أفضل من الواقع")
        if "peak" in st:
            L.append(f"• أعلى سعر خلال 24 ساعة: الوسيط {st['peak']['median']*100:+.0f}% · تضاعفت {st['peak']['x2']*100:.0f}% منها "
                     "(هذا الحد الأقصى النظري، لا يمكن البيع عند القمة دائماً)")
    else:
        L.append("\n📏 النتائج بعد 24 ساعة تظهر من الغد (نحتاج يوماً كاملاً من المتابعة).")
    return "\n".join(L)


class LaunchTracker:
    def __init__(self, db, jupiter, settings):
        self.db, self.jupiter, self.s = db, jupiter, settings

    async def discover(self) -> int:
        now = time.time()
        records = []
        for cat, iv in SOURCES:
            try:
                records += await self.jupiter.top_tokens_raw(cat, iv, 100)
            except Exception as e:
                logger.warning(f"launches {cat}/{iv}: {e}")
        known = await self.db.launch_mints()
        new = {}
        for t in records:
            m = extract(t, now)
            if m and m["mint"] not in known and m["mint"] not in new and is_launch(m):
                m["record"] = t
                new[m["mint"]] = m
        if new:
            await self.db.save_launches(int(now), list(new.values()))
        return len(new)

    async def track(self) -> int:
        mints = await self.db.launch_mints(since_ts=int(time.time() - self.s.LAUNCH_TRACK_DAYS * 86400))
        if not mints:
            return 0
        px = await self.jupiter.prices(list(mints), high=False)
        await self.db.save_jup_prices(int(time.time()) // 60 * 60,
                                      {m: v["price"] for m, v in px.items() if v.get("price")})
        return len(px)

    async def report(self, sniper=None) -> str:
        now = int(time.time())
        today = await self.db.launches_between(now - 86400, now)
        followed = await self.db.launch_outcomes(now - 2 * 86400, now - 86400)
        txt = format_launches(today, outcome_stats(followed), len(followed))
        if sniper is not None:
            txt += await sniper.summary_text()
        return txt


# ---------------------------------------------------------------- paper sniping (research)
SNIPE_PRICE_TOL = 0.25


class LaunchSniper:
    """Paper-only sniping of new launches (2026-11-30, Abdullah). Every SNIPE_SCAN_SEC it looks at
    Jupiter's 5-minute trending/traded lists for coins < 1 day old that pass the safety checks
    (mint/freeze authority off, not suspicious, top holders <= SNIPE_MAX_TOP10) with liquidity and
    volume floors, buy pressure between SNIPE_MIN_BUY_SHARE and SNIPE_MAX_BUY_SHARE (above that it
    is usually bots/wash trading), market cap <= SNIPE_MAX_MCAP_LIQ x liquidity (ABR 11-30: 470M$
    on 0.76M$ liquidity) and rising holders. It "buys" 20$ at the
    Jupiter price + SNIPE_SLIP, then rides the move: stop SNIPE_STOP below entry, and a trailing
    stop SNIPE_TRAIL below the highest price that sells everything at once; time stop
    SNIPE_MAX_HOURS. Prices every SNIPE_POLL_SEC. A coin without a price for 30 min counts as
    -100% (dead). Results in table snipe_trades, never in the paper/live books."""

    KEY = "snipe_positions"

    def __init__(self, db, jupiter, state, settings, notify=None):
        self.db, self.jupiter, self.state, self.s, self.notify = db, jupiter, state, settings, notify

    async def positions(self) -> dict:
        import json
        raw = await self.state.get_meta(self.KEY)
        return json.loads(raw) if raw else {}

    async def _save(self, pos: dict) -> None:
        import json
        await self.state.set_meta(self.KEY, json.dumps(pos))

    def candidate(self, m: dict) -> bool:
        t = m.get("record") or {}
        audit = t.get("audit") or {}
        top = m.get("top_holders_pct")
        return (m.get("age_days") is not None and m["age_days"] < 1
                and m["liquidity"] >= MIN_LIQ and m["volume_24h"] >= MIN_VOL
                and audit.get("mintAuthorityDisabled") is True and audit.get("freezeAuthorityDisabled") is True
                and not audit.get("isSus")
                and (top is None or top <= self.s.SNIPE_MAX_TOP10)
                and self.s.SNIPE_MIN_BUY_SHARE <= (m.get("buy_share") or 0) <= self.s.SNIPE_MAX_BUY_SHARE
                and (not m["liquidity"] or m["mcap"] / m["liquidity"] <= self.s.SNIPE_MAX_MCAP_LIQ)
                and m["holder_chg_24h"] > 0)

    async def scan(self) -> list[str]:
        now = time.time()
        pos = await self.positions()
        if len(pos) >= self.s.SNIPE_MAX_OPEN:
            return []
        done = await self.db.snipe_mints()
        records = []
        for cat in ("toptrending", "toptraded"):
            try:
                records += await self.jupiter.top_tokens_raw(cat, "5m", 100)
            except Exception as e:
                logger.warning(f"snipe {cat}: {e}")
        bought, cands = [], []
        for t in records:
            m = extract(t, now)
            if not m or m["mint"] in pos or m["mint"] in done or not m["price"]:
                continue
            m["record"] = t
            if self.candidate(m) and m["mint"] not in {c["mint"] for c in cands}:
                cands.append(m)
        # the list record's price can be absurd (Fatcoin 12-13: list price 1.267 and "liquidity"
        # 216M$, real Price V3 price 3.7e-05 -> a fake -100% trade). Buy only at a Price V3 price
        # that agrees with the record within SNIPE_PRICE_TOL.
        px = {}
        if cands:
            try:
                px = await self.jupiter.prices([c["mint"] for c in cands], high=False)
            except Exception as e:
                logger.warning(f"snipe prices: {e}")
                return []
        for m in cands:
            live = (px.get(m["mint"]) or {}).get("price")
            if not live or abs(live / m["price"] - 1) > SNIPE_PRICE_TOL:
                logger.info(f"snipe skip {m['symbol']}: list price {m['price']:.4g} vs Price V3 {live or 0:.4g}")
                continue
            entry = live * (1 + self.s.SNIPE_SLIP)
            pos[m["mint"]] = {"symbol": m["symbol"], "entry": entry, "peak": entry, "opened": now,
                              "last_seen": now, "stop": entry * (1 - self.s.SNIPE_STOP),
                              "info": {k: m.get(k) for k in ("age_days", "mcap", "liquidity", "volume_24h",
                                                             "buy_share", "holders", "holder_chg_24h",
                                                             "chg_1h", "chg_24h", "launchpad")}}
            await self.db.snipe_open(m["mint"], m["symbol"], now)
            bought.append(m["symbol"])
            logger.info(f"snipe buy {m['symbol']} {m['mint']} @ {entry:.4g} (age {m['age_days']*24:.1f} h, "
                        f"liq {m['liquidity']:.0f}$, buy share {m['buy_share']:.2f})")
            if self.notify:
                await self.notify(f"🎯 <b>قنص تجريبي</b>: شراء {escape(m['symbol'])} بـ20$ · العمر {_age(m['age_days'])} · "
                                  f"قيمة {_usd(m['mcap'])} · سيولة {_usd(m['liquidity'])} · شراء "
                                  f"{m['buy_share']*100:.0f}% · يبيع كل شيء عند هبوط "
                                  f"{min(self.s.SNIPE_TRAIL, self.s.SNIPE_STOP)*100:.0f}% من أعلى سعر (من سعر الدخول في البداية)")
            if len(pos) >= self.s.SNIPE_MAX_OPEN:
                break
        if bought:
            await self._save(pos)
        return bought

    async def manage(self) -> int:
        pos = await self.positions()
        if not pos:
            return 0
        now = time.time()
        px = await self.jupiter.prices(list(pos), high=False)
        closed = 0
        for mint in list(pos):
            p = pos[mint]
            price = (px.get(mint) or {}).get("price")
            reason = None
            if price:
                p["last_seen"] = now
                prev = p.get("prev") or p["entry"]
                p["prev"] = price
                # a single odd Jupiter tick (thin new pools) must not move the peak or fire the stop:
                # the peak only counts what held for two polls in a row, and the stop needs two
                # polls below it (VIDA 12-02: "peak +168%", sold at -3% right after)
                confirmed_high = min(price, prev)
                if confirmed_high > p["peak"]:
                    if confirmed_high > p["entry"] * 1.5 and confirmed_high > p["peak"] * 1.2:
                        logger.info(f"snipe {p['symbol']}: new peak {confirmed_high/p['entry']*100-100:+.0f}% "
                                    f"(ticks {prev:.4g} -> {price:.4g})")
                    p["peak"] = confirmed_high
                p["stop"] = max(p["stop"], p["peak"] * (1 - self.s.SNIPE_TRAIL))
                if max(price, prev) <= p["stop"]:
                    reason = "وقف متحرك" if p["peak"] > p["entry"] * 1.02 else "وقف خسارة"
                elif now - p["opened"] >= self.s.SNIPE_MAX_HOURS * 3600:
                    reason = "وقف زمني"
                exit_px = price * (1 - self.s.SNIPE_SLIP)
            elif now - p["last_seen"] >= 1800:
                reason, exit_px = "اختفى السعر (انهارت)", 0.0
            if not reason:
                continue
            ret = exit_px / p["entry"] - 1
            pnl = 20.0 * ret
            logger.info(f"snipe {p['symbol']} sold ({reason}): entry {p['entry']:.4g}, peak {p['peak']:.4g} "
                        f"({p['peak']/p['entry']*100-100:+.0f}%), last {price if price else 0:.4g}, ret {ret*100:+.1f}%")
            await self.db.snipe_close(mint, now, p["entry"], exit_px, p["peak"], ret, pnl, reason, p.get("info"))
            closed += 1
            if self.notify:
                await self.notify(f"{'✅' if pnl > 0 else '🔻'} <b>قنص تجريبي</b>: بيع {escape(p['symbol'])} ({reason}) · "
                                  f"{ret*100:+.0f}% · {pnl:+.2f}$ · أعلى سعر كان {p['peak']/p['entry']*100-100:+.0f}%")
            del pos[mint]
        await self._save(pos)
        return closed

    async def summary_text(self) -> str:
        now = time.time()
        day = await self.db.snipe_closed_since(now - 86400)
        allr = await self.db.snipe_closed_since(0)
        pos = await self.positions()

        def line(rows):
            if not rows:
                return "لا صفقات مغلقة"
            pnl = sum(r["pnl_usd"] for r in rows)
            wins = sum(1 for r in rows if r["pnl_usd"] > 0)
            med = statistics.median(r["ret"] for r in rows) * 100
            return f"{len(rows)} صفقة · رابحة {wins} ({wins/len(rows)*100:.0f}%) · صافي {pnl:+.2f}$ · وسيط {med:+.0f}%"
        return (f"\n\n🎯 <b>قنص الإطلاقات (تجريبي، 20$ للصفقة)</b>\n• آخر 24 ساعة: {line(day)}\n"
                f"• منذ البداية: {line(allr)}\n• مفتوحة الآن: {len(pos)}")
