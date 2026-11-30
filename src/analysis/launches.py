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
         f"(عمرها < يومين، سيولة ≥ {_usd(MIN_LIQ)}، حجم ≥ {_usd(MIN_VOL)})"]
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

    async def report(self) -> str:
        now = int(time.time())
        today = await self.db.launches_between(now - 86400, now)
        followed = await self.db.launch_outcomes(now - 2 * 86400, now - 86400)
        return format_launches(today, outcome_stats(followed), len(followed))
