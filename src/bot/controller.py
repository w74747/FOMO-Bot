"""Telegram control panel. Only ALLOWED_ADMIN_CHAT_ID can use it."""
import asyncio
import json
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from html import escape

from loguru import logger
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, filters

from src.analysis.backtest import bt_kwargs
from src.analysis.optimizer import optimize
from src.bot.reasons import ar_reason
from src.bot.report import build_report, strategy_closes
from src.trading.monitor import fmt_price
from src.trading.strategy import PARAM_NAMES, load_params

MAX_LEN = 4000


def split_message(text: str, limit: int = MAX_LEN) -> list[str]:
    """Split on line breaks so an HTML tag (<b>…</b>) is never cut in half."""
    chunks, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:                 # a single huge line: hard cut (rare)
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if cur and len(cur) + 1 + len(line) > limit:
            chunks.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        chunks.append(cur)
    return chunks or [""]

COMMANDS = [
    ("status", "حالة البوت والرصيد"),
    ("watchlist", "العملات المرشحة ومستويات الدخول"),
    ("positions", "المراكز المفتوحة"),
    ("history", "آخر الصفقات"),
    ("scan", "تشغيل مسح جديد الآن"),
    ("token", "تحليل عملة: /token <عنوان أو رابط>"),
    ("watch", "اقتراح عملة للمراقبة: /watch <عنوان أو رابط>"),
    ("unwatch", "إزالة عملة اقترحتها: /unwatch <عنوان>"),
    ("ban", "منع عملة من التداول: /ban <عنوان> [ساعات]"),
    ("unban", "رفع المنع عن عملة: /unban <عنوان>"),
    ("mylist", "العملات التي اقترحتها"),
    ("report", "تقرير الأداء والتقدم نحو التداول الحقيقي"),
    ("collect", "جمع بيانات تاريخية لعملات إضافية"),
    ("optimize", "اختبار مئات الإعدادات على البيانات المخزنة"),
    ("apply", "تطبيق إعداد من نتائج /optimize: /apply 1"),
    ("regime", "هل حالة السوق العامة تؤثر على نجاح الصفقات؟"),
    ("reconcile", "مطابقة صفقاتنا الفعلية مع الاختبار صفقة بصفقة"),
    ("whatif", "ماذا لو ألغينا فلتر الاتجاه؟ /whatif [عنوان] (تحليل فقط)"),
    ("finetest", "اختبار الاستراتيجية على شموع 5 دقائق (تحليل فقط)"),
    ("finegrid", "بحث أفضل الإعدادات على شموع 5 دقائق (تحليل فقط)"),
    ("flow", "ضغط الشراء والبيع والمحافظ الذكية لعملات المراقبة (تحليل فقط)"),
    ("wallets", "المحافظ الذكية المكتشفة من Birdeye"),
    ("market", "تقرير أعلى 20 عملة ارتفاعاً + فرص البوت (يُحفظ في قاعدة البيانات)"),
    ("variants", "تجارب أفكار مختلفة (كسر القمة، طرق خروج) على شموع 5 دقائق"),
    ("rise", "كم ارتفعت عملاتنا بعد شرائنا مقارنة بما حققناه"),
    ("factors", "ما الذي يميز الصفقات الرابحة؟ (عوامل الدخول)"),
    ("signals", "اختبار إشارات الدخول: التدفق والمحافظ الذكية والملاك والسوق"),
    ("params", "الإعدادات الحالية للاستراتيجية"),
    ("resetparams", "العودة للإعدادات الافتراضية"),
    ("wallet", "المحفظة الحقيقية والرصيد"),
    ("live", "التداول الحقيقي: /live auto | on | off"),
    ("livetest", "اختبار جولة حقيقية صغيرة (2$)"),
    ("stop", "طوارئ: بيع كل المراكز الحقيقية وإيقاف الحقيقي"),
    ("pause", "إيقاف فتح صفقات جديدة"),
    ("resume", "استئناف فتح الصفقات"),
    ("closeall", "إغلاق كل المراكز"),
    ("help", "قائمة الأوامر"),
]


class TelegramController:
    def __init__(self, token: str, admin_chat_id: int, settings):
        self.admin = admin_chat_id
        self.s = settings
        self.app = Application.builder().token(token).build()
        # set later by main.py
        self.state = self.db = self.scanner = self.monitor = self.live = self.autopilot = None
        self._bg: set[asyncio.Task] = set()
        self._busy: set[str] = set()
        self._register()

    def bind(self, state, db, scanner, monitor, live=None, autopilot=None):
        self.state, self.db, self.scanner, self.monitor = state, db, scanner, monitor
        self.live, self.autopilot = live, autopilot

    # ------------------------------------------------------------ lifecycle
    async def start(self):
        await self.app.initialize()
        await self.app.bot.delete_webhook(drop_pending_updates=True)
        try:
            await self.app.bot.set_my_commands([BotCommand(c, d) for c, d in COMMANDS])
        except Exception as e:
            logger.warning(f"set_my_commands failed: {e}")
        await self.app.start()
        await self.app.updater.start_polling(drop_pending_updates=True)
        logger.info("Telegram polling started.")

    async def stop(self):
        try:
            await self.app.updater.stop()
            await self.app.stop()
            await self.app.shutdown()
        except Exception as e:
            logger.warning(f"telegram shutdown: {e}")

    async def send(self, text: str):
        for chunk in split_message(text):
            try:
                await self.app.bot.send_message(self.admin, chunk, parse_mode=ParseMode.HTML,
                                                disable_web_page_preview=True)
            except Exception as e:
                logger.error(f"Telegram send failed: {e}")

    # ------------------------------------------------------------ handlers
    def _register(self):
        admin = filters.Chat(chat_id=self.admin)
        table = {
            "start": self.cmd_start, "help": self.cmd_start, "status": self.cmd_status,
            "watchlist": self.cmd_watchlist, "positions": self.cmd_positions, "history": self.cmd_history,
            "scan": self.cmd_scan, "token": self.cmd_token, "pause": self.cmd_pause,
            "resume": self.cmd_resume, "closeall": self.cmd_closeall, "report": self.cmd_report,
            "collect": self.cmd_collect, "optimize": self.cmd_optimize, "apply": self.cmd_apply,
            "regime": self.cmd_regime, "reconcile": self.cmd_reconcile, "whatif": self.cmd_whatif, "finetest": self.cmd_finetest, "finegrid": self.cmd_finegrid, "flow": self.cmd_flow,
            "wallets": self.cmd_wallets, "market": self.cmd_market, "variants": self.cmd_variants, "rise": self.cmd_rise, "factors": self.cmd_factors, "signals": self.cmd_signals,
            "params": self.cmd_params, "resetparams": self.cmd_resetparams,
            "watch": self.cmd_watch, "unwatch": self.cmd_unwatch, "mylist": self.cmd_mylist,
            "ban": self.cmd_ban, "unban": self.cmd_unban,
            "wallet": self.cmd_wallet, "live": self.cmd_live, "livetest": self.cmd_livetest, "stop": self.cmd_stop,
        }
        for name, fn in table.items():
            self.app.add_handler(CommandHandler(name, self._logged(name, fn), filters=admin))
        self.app.add_handler(CallbackQueryHandler(self.on_button))
        self.app.add_error_handler(self.on_error)

    def _logged(self, name, fn):
        async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
            logger.info(f"command /{name} args={context.args}")
            await fn(update, context)
        return wrapper

    async def on_error(self, update, context: ContextTypes.DEFAULT_TYPE):
        err = context.error
        if isinstance(err, Exception) and type(err).__name__ in ("Conflict", "NetworkError", "TimedOut"):
            logger.warning(f"telegram transient: {type(err).__name__}")
            return
        logger.opt(exception=err).error(f"handler error: {err!r}")
        try:
            await self.send(f"❌ خطأ داخلي: <code>{escape(type(err).__name__)}: {escape(str(err))[:400]}</code>")
        except Exception:
            pass

    def _spawn(self, coro):
        t = asyncio.create_task(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    async def _reply(self, update: Update, text: str, markup=None):
        msg = update.effective_message
        for i, chunk in enumerate(split_message(text)):
            await msg.reply_text(chunk, parse_mode=ParseMode.HTML,
                                 reply_markup=markup if i == 0 else None, disable_web_page_preview=True)

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("📊 الحالة", callback_data="status"),
             InlineKeyboardButton("👀 المراقبة", callback_data="watchlist")],
            [InlineKeyboardButton("📂 المراكز", callback_data="positions"),
             InlineKeyboardButton("🔎 مسح الآن", callback_data="scan")],
        ])
        cmds = "\n".join(f"/{c} — {escape(d)}" for c, d in COMMANDS)
        await self._reply(update, f"🌊 <b>Wave Bot</b> — وضع: <b>{self.s.TRADING_MODE}</b>\n\n{cmds}", kb)

    async def on_button(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        q = update.callback_query
        if not update.effective_chat or update.effective_chat.id != self.admin:
            await q.answer()
            return
        await q.answer()
        handler = {"status": self.cmd_status, "watchlist": self.cmd_watchlist,
                   "positions": self.cmd_positions, "scan": self.cmd_scan}.get(q.data)
        if handler:
            await handler(update, context)

    async def status_text(self) -> str:
        bal = await self.state.get_balance(self.s.PAPER_START_BALANCE_USD)
        pnl = await self.state.get_daily_pnl()
        positions = await self.state.get_positions()
        watch = await self.state.get_watchlist()
        paused = await self.state.is_paused()
        last_scan = await self.state.get_meta("last_scan")
        ago = f"منذ {(time.time() - int(last_scan)) / 60:.0f} دقيقة" if last_scan else "لم يتم بعد"
        armed = sum(1 for w in watch.values() if w.get("status") == "armed")
        tick_age = time.time() - self.monitor.last_tick if self.monitor and self.monitor.last_tick else None
        rows = await self.db.closed_positions() if self.db else []
        paper = [r for r in strategy_closes(rows) if (r.get('mode') or 'paper') == 'paper']
        manual = sum(1 for r in rows if r not in strategy_closes(rows) and (r.get('mode') or 'paper') == 'paper')
        lines = [
            f"📊 <b>الحالة</b> — وضع <b>{self.s.TRADING_MODE}</b>{' ⏸ متوقف' if paused else ''}",
            f"الرصيد الورقي: <b>{bal:,.2f}$</b> · ربح/خسارة اليوم: <b>{pnl:+.2f}$</b> (الحد −{self.s.DAILY_LOSS_LIMIT_USD:.0f}$)",
            f"المراكز المفتوحة: {len(positions)}/{self.s.MAX_OPEN_POSITIONS} · قائمة المراقبة: {len(watch)} (جاهزة للشراء: {armed})",
            f"آخر مسح: {ago} · مراقب الأسعار: {'يعمل' if tick_age is not None and tick_age < 120 else 'متأخر/لم يبدأ'}",
        ]
        if paper or manual:
            wins = sum(1 for r in paper if (r["pnl_usd"] or 0) > 0)
            net = sum(r["pnl_usd"] or 0 for r in paper)
            lines.append(f"صفقات الاستراتيجية المغلقة: {len(paper)}/{self.s.LIVE_MIN_PAPER_TRADES} · رابحة: {wins} · "
                         f"صافي: {net:+.2f}$" + (f" · (مستبعد يدوي: {manual})" if manual else ""))
        if self.live:
            on = await self.state.live_enabled()
            lp = await self.state.get_positions("live")
            lpnl = await self.state.get_daily_pnl("live")
            auto = self.autopilot and await self.autopilot.is_auto()
            mode = ("تلقائي — " if auto else "") + ("يعمل" if on else "متوقف")
            lines.append(f"💰 الحقيقي: <b>{mode}</b> · مراكز {len(lp)}/{self.s.LIVE_MAX_OPEN_POSITIONS} · "
                         f"اليوم {lpnl:+.2f}$ (الحد −{self.s.LIVE_DAILY_LOSS_USD:.0f}$) · صفقة {self.s.LIVE_POSITION_USD:.0f}$")
            why = await self.state.health_block(self.s)
            h = await self.state.get_health()
            val = f"{h['value']:+.2f}%" if h and h.get("value") is not None else "—"
            lines.append(f"🩺 صحة الاستراتيجية: {val} — " + (f"⛔ {escape(why)}" if why else "✅ تسمح بالحقيقي"))
            if auto:
                lines.append("🤖 " + await self.autopilot.evaluate())
        else:
            lines.append("💰 الحقيقي: غير مهيأ (يحتاج WALLET_PRIVATE_KEY وSOLANA_RPC_URL وJUPITER_API_KEY)")
        return "\n".join(lines)

    async def cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self._reply(update, await self.status_text())

    async def cmd_watchlist(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        watch = await self.state.get_watchlist()
        if not watch:
            await self._reply(update, "قائمة المراقبة فارغة. استخدم /scan لتشغيل مسح.")
            return
        icons = {"waiting": "⏳", "armed": "🎯", "holding": "📂"}
        prices = await self.monitor.jupiter.prices(list(watch)) if self.monitor else {}
        lines = ["👀 <b>قائمة المراقبة</b>"]
        for w in sorted(watch.values(), key=lambda x: -x.get("score", 0)):
            cur = prices.get(w["mint"], {}).get("price")
            if w.get("status") == "holding":
                where = f"📂 مركز مفتوح (الآن {fmt_price(cur)})" if cur else "📂 مركز مفتوح"
            elif cur:
                gap = cur / w["entry"] - 1
                where = (f"الآن {fmt_price(cur)} · "
                         + (f"يحتاج هبوط {gap / (1 + gap):.0%} للوصول للدخول" if gap > 0 else "داخل منطقة الشراء"))
            else:
                where = "⚠️ لا يوجد سعر لحظي من Jupiter، فلا يمكن للبوت الدخول فيها"
            lines.append(
                f"{icons.get(w.get('status'), '•')} <b>{escape(w['symbol'])}</b> تقييم {w.get('score', 0):.0f} · "
                f"هبوط {w['median_drop']:.0%} / صعود {w['median_rise']:.0%} · دورة ~{w.get('avg_cycle_hours', 0):.0f}س\n"
                f"   قمة {fmt_price(w['ref_high'])} → دخول {fmt_price(w['entry'])} · وقف {fmt_price(w['stop'])} · "
                f"R/R {w.get('reward_risk', 0):.1f} · اختبار {w.get('bt_trades', 0)} صفقات {w.get('bt_return', 0):+.0f}%\n"
                f"   {where}\n"
                f"   <code>{w['mint']}</code>"
            )
        await self._reply(update, "\n".join(lines))

    async def cmd_positions(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        books = [("paper", "📝 ورقي"), ("live", "💰 حقيقي")]
        allpos = [(label, mint, p) for book, label in books for mint, p in (await self.state.get_positions(book)).items()]
        if not allpos:
            await self._reply(update, "لا توجد مراكز مفتوحة.")
            return
        prices = await self.monitor.jupiter.prices(list({m for _, m, _ in allpos}))
        lines = ["📂 <b>المراكز المفتوحة</b>"]
        for label, mint, p in allpos:
            cur = prices.get(mint, {}).get("price")
            unreal = (cur / p["entry_price"] - 1) if cur else None
            hours_left = max(0, (p["time_stop_at"] - time.time()) / 3600)
            now_txt = f" الآن {fmt_price(cur)} ({unreal:+.1%})" if cur else ""
            lines.append(
                f"• {label} <b>{escape(p['symbol'])}</b> {p['cost_usd']:.2f}$ دخول {fmt_price(p['entry_price'])}{now_txt}\n"
                f"   هدف1 {fmt_price(p['tp1'])}{' ✅' if p['tp1_hit'] else ''} · "
                f"{'وقف متحرك' if p['tp1_hit'] else 'وقف'} {fmt_price(p['stop'])} · "
                f"أعلى سعر {fmt_price(p.get('peak', p['entry_price']))} · "
                f"{'' if p['tp1_hit'] else f'متبقٍ {hours_left:.0f} س · '}محقق {p['realized_usd']:+.2f}$")
        await self._reply(update, "\n".join(lines))

    async def cmd_history(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        rows = await self.db.recent_trades(15) if self.db else []
        if not rows:
            await self._reply(update, "لا يوجد سجل صفقات بعد (أو قاعدة البيانات غير متصلة).")
            return
        lines = ["🧾 <b>آخر الصفقات</b>"]
        for r in rows:
            pnl = f" · {r['pnl_usd']:+.2f}$" if r["pnl_usd"] is not None else ""
            lines.append(f"{r['created_at']:%m-%d %H:%M} {r['side']} <b>{escape(r['symbol'] or '?')}</b> "
                         f"{r['usd']:.2f}${pnl} {escape(r['reason'] or '')}")
        await self._reply(update, "\n".join(lines))

    async def cmd_scan(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if self.scanner.running:
            await self._reply(update, "⏳ يوجد مسح قيد التشغيل بالفعل.")
            return
        await self._reply(update, "🔎 بدأ المسح… قد يستغرق بضع دقائق بسبب حدود الـ API المجانية. ستصلك النتيجة هنا.")
        self._spawn(self.scanner.run())

    async def cmd_token(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not context.args:
            await self._reply(update, "الاستخدام: <code>/token عنوان_العملة</code> أو الصق رابطها من Birdeye أو DexScreener أو pump.fun")
            return
        await self._reply(update, "⏳ جارٍ التحليل…")
        self._spawn(self._analyze_and_report(" ".join(context.args), add=False))

    async def cmd_watch(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not context.args:
            await self._reply(update, "الاستخدام: <code>/watch عنوان_العملة</code> أو الصق رابطها.\n"
                                      "يحللها البوت بنفس قواعده؛ إن قُبلت تدخل قائمة المراقبة، ويعيد فحصها في كل مسح.")
            return
        await self._reply(update, "⏳ جارٍ تحليل العملة المقترحة…")
        self._spawn(self._analyze_and_report(" ".join(context.args), add=True))

    async def cmd_unwatch(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        from src.analysis.scanner import extract_address
        mint = extract_address(" ".join(context.args or []))
        if not mint:
            await self._reply(update, "الاستخدام: <code>/unwatch عنوان_العملة</code>")
            return
        await self.state.remove_manual(mint)
        held = mint in await self.state.held_mints()
        if not held:
            await self.state.remove_watch_item(mint)
        await self._reply(update, "🗑 أُزيلت من قائمتك." + (" عليها مركز مفتوح وسيُدار حتى الخروج." if held else ""))

    async def cmd_mylist(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        manual = await self.state.get_manual()
        if not manual:
            await self._reply(update, "لم تقترح أي عملة بعد. استخدم <code>/watch عنوان_العملة</code>")
            return
        watch = await self.state.get_watchlist()
        lines = ["⭐ <b>العملات التي اقترحتها</b> (يُعاد فحصها في كل مسح)"]
        for m in manual:
            w = watch.get(m)
            state = f"في المراقبة: <b>{escape(w['symbol'])}</b> تقييم {w.get('score', 0):.0f}" if w else "غير مقبولة حالياً"
            lines.append(f"• {state}\n   <code>{m}</code>")
        await self._reply(update, "\n".join(lines))

    async def _analyze_and_report(self, text: str, add: bool):
        try:
            mint = await self.scanner.resolve_mint(text)
            if not mint:
                await self.send("لم أجد عنوان عملة صالحاً في الرسالة.")
                return
            a, prefilter_reason = await self.scanner.analyze_manual(mint)
        except Exception as e:
            logger.exception("manual analysis failed")
            await self.send(f"❌ فشل التحليل: {escape(str(e))[:300]}")
            return
        if a is None:
            await self.send(f"❌ لم أستطع تحليلها: {escape(ar_reason(prefilter_reason or 'no supported pool'))}\n<code>{mint}</code>")
            return
        if prefilter_reason and prefilter_reason not in a.reasons:
            a.reasons.insert(0, prefilter_reason)
        lines = self._format_analysis(a)
        if add:
            await self.state.add_manual(mint)
            if a.accepted:
                if await self.state.in_cooldown(mint):
                    lines.append("⏳ مقبولة لكنها في فترة تهدئة؛ ستدخل المراقبة تلقائياً بعد انتهائها.")
                else:
                    import time as _t
                    held = await self.state.held_mints()
                    prev = (await self.state.get_watchlist()).get(mint, {})
                    await self.state.set_watch_item(mint, self.scanner.watch_item(a, prev, held, int(_t.time()), manual=True))
                    lines.append("👀 <b>أُضيفت إلى قائمة المراقبة</b>، وسيُعاد فحصها في كل مسح.")
            else:
                lines.append("📌 حُفظت في قائمتك (/mylist): سيعيد البوت فحصها في كل مسح، وتدخل المراقبة إذا أصبحت مناسبة.")
        await self.send("\n".join(lines))

    def _format_analysis(self, a) -> list[str]:
        p, st, pl, bt = a.pool, a.stats, a.plan, a.bt
        lines = [f"🧪 <b>{escape(p.symbol)}</b> — {escape(p.name)}",
                 f"السيولة {p.liquidity_usd:,.0f}$ · حجم 24س {p.volume_24h_usd:,.0f}$ · العمر {p.age_days:.0f} يوم",
                 f"<code>{p.mint}</code>"]
        if st:
            lines.append(
                f"موجات مكتملة: {st.n_cycles} · وسيط الهبوط {st.median_drop:.0%} · وسيط الصعود {st.median_rise:.0%}\n"
                f"نسبة التعافي: {st.recovery_rate:.0%} · مدة الدورة ~{st.avg_cycle_hours:.0f} س · "
                f"الاتجاه {st.trend_pct_day:+.1f}%/يوم · القيعان {st.lows_trend_pct_day:+.1f}%/يوم\n"
                f"التقييم: <b>{a.score:.0f}</b>/100")
        if pl:
            lines.append(f"الخطة: دخول {fmt_price(pl.entry)} · هدف1 {fmt_price(pl.tp1)} · "
                         f"وقف {fmt_price(pl.stop)} · R/R {pl.reward_risk:.1f} · تكلفة الجولة ~{pl.cost_pct:.1%}")
        if bt:
            lines.append(f"الاختبار التاريخي ({bt.test_days:.0f} يوم): {bt.trades} صفقات · فوز {bt.win_rate:.0%} · "
                         f"عائد {bt.total_return_pct:+.1f}% · أسوأ صفقة {bt.worst_trade_pct:+.1f}%")
        if a.top10 is not None:
            lines.append(f"أكبر الملاك: {a.top10:.0%}")
        lines.append("✅ <b>مقبولة</b>" if a.accepted else
                     "❌ <b>مرفوضة</b>: " + escape("، ".join(ar_reason(r) for r in a.reasons)))
        return lines

    async def cmd_pause(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self.state.set_paused(True)
        await self._reply(update, "⏸ تم إيقاف فتح صفقات جديدة. المراكز المفتوحة ما زالت تُدار (أهداف ووقف).")

    async def cmd_resume(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self.state.set_paused(False)
        await self._reply(update, "▶️ تم الاستئناف.")

    async def cmd_closeall(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        n = await self.monitor.close_all()
        await self._reply(update, f"تم إغلاق {n} مركز." if n else "لا توجد مراكز مفتوحة.")

    # ------------------------------------------------------------ research commands
    async def cmd_report(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self._reply(update, await build_report(self.db, self.state, self.s,
                                                          equity=self.monitor.live_equity if self.live else None))

    def _guard(self, name: str) -> bool:
        if name in self._busy:
            return False
        self._busy.add(name)
        return True

    async def cmd_collect(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self.db.ready:
            await self._reply(update, "قاعدة البيانات غير متصلة.")
            return
        if not self._guard("collect"):
            await self._reply(update, "⏳ عملية جمع البيانات تعمل بالفعل.")
            return
        n = int(context.args[0]) if context.args and context.args[0].isdigit() else 60
        await self._reply(update, f"🗄 بدأ جمع البيانات التاريخية لحتى {n} عملة (رابحة وخاسرة)… قد يستغرق دقائق.")

        async def job():
            try:
                pools, candles = await self.scanner.collect(n)
                stats = await self.db.candle_stats()
                await self.send(f"🗄 تم: {pools} عملة جديدة، {candles:,} شمعة. "
                                f"الإجمالي المخزن: {stats.get('pools', 0)} عملة. الآن يمكنك تشغيل /optimize")
            except Exception as e:
                await self.send(f"❌ فشل جمع البيانات: {escape(str(e))}")
            finally:
                self._busy.discard("collect")
        self._spawn(job())

    async def cmd_optimize(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self.db.ready:
            await self._reply(update, "قاعدة البيانات غير متصلة.")
            return
        if not self._guard("optimize"):
            await self._reply(update, "⏳ التحسين يعمل بالفعل.")
            return
        await self._reply(update, "🧪 بدأ اختبار الإعدادات على كل البيانات المخزنة… ستصلك النتيجة هنا.")
        self._spawn(self._optimize_job())

    async def cmd_regime(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self.db.ready:
            await self._reply(update, "قاعدة البيانات غير متصلة.")
            return
        if not self._guard("regime"):
            await self._reply(update, "⏳ التحليل يعمل بالفعل.")
            return
        await self._reply(update, "🌡 بدأ تحليل أثر حالة السوق… ستصلك النتيجة هنا (دقيقة أو اثنتان).")
        self._spawn(self.regime_job(send=True))

    async def cmd_reconcile(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self.db.ready:
            await self._reply(update, "قاعدة البيانات غير متصلة.")
            return
        if not self._guard("reconcile"):
            await self._reply(update, "⏳ المطابقة تعمل بالفعل.")
            return
        await self._reply(update, "🔍 بدأت مطابقة الصفقات مع الاختبار… (دقيقة تقريباً)")
        self._spawn(self.reconcile_job(send=True))

    async def _actual_paper_trades(self) -> list[dict]:
        """Closed paper trades (every signal) with their real entry/exit prices."""
        closes = [r for r in strategy_closes(await self.db.closed_positions())
                  if (r.get("mode") or "paper") == "paper"]
        trades = await self.db.all_trades("paper")
        actual = []
        for c in closes:
            o = c["opened_at"].timestamp() if c.get("opened_at") else None
            e = c["closed_at"].timestamp() if c.get("closed_at") else None
            if not o or not e:
                continue
            mine = [t for t in trades if t["mint"] == c["mint"]]
            buy = min((t for t in mine if t["side"] == "BUY"),
                      key=lambda t: abs(t["created_at"].timestamp() - o), default=None)
            sells = [t for t in mine if t["side"] == "SELL" and o - 60 <= t["created_at"].timestamp() <= e + 60]
            actual.append({"mint": c["mint"], "symbol": c.get("symbol"), "opened_at": o, "closed_at": e,
                           "ret": c.get("return_pct") or 0.0, "reason": c.get("exit_reason"),
                           "mode": c.get("tier") or "paper",
                           "entry_price": buy["price"] if buy and abs(buy["created_at"].timestamp() - o) < 300 else None,
                           "exit_price": sells[-1]["price"] if sells else None})
        return actual

    async def _datasets_by_mint(self, mints: set[str] | None = None) -> dict:
        """{mint: ([candle tuples], liquidity)} for the most liquid stored pool of each coin."""
        best = {}
        for p in await self.db.tracked_pools(min_candles=100):
            if mints is not None and p["mint"] not in mints:
                continue
            cur = best.get(p["mint"])
            if not cur or (p.get("liquidity_usd") or 0) > (cur.get("liquidity_usd") or 0):
                best[p["mint"]] = p
        out = {}
        for mint, p in best.items():
            candles = await self.db.load_candles(p["pool"])
            out[mint] = ([tuple(c) for c in candles], float(p["liquidity_usd"] or 100_000))
        return out

    async def diagnose_job(self, send: bool = True) -> str | None:
        from datetime import datetime

        from src.analysis.diagnose import diagnose, format_diagnose
        try:
            rows = strategy_closes(await self.db.closed_positions())
            closes = [{"opened_at": r["opened_at"].timestamp() if r.get("opened_at") else 0,
                       "ret": r.get("return_pct") or 0.0, "pnl": r.get("pnl_usd") or 0.0,
                       "reason": r.get("exit_reason"), "mode": r.get("mode") or "paper", "tier": r.get("tier"),
                       "entry_gap": r.get("entry_gap_pct"), "exit_gap": r.get("exit_gap_pct")} for r in rows]
            actual = await self._actual_paper_trades()
            datasets = await self._datasets_by_mint(None)
            jup = {}
            for mint in await self.db.jup_mints():
                if mint in datasets:
                    jup[mint] = await self.db.jup_hourly(mint)
            eras = [("قبل الاختبار الواقعي", 0.0),
                    ("الاختبار الواقعي", datetime.fromisoformat("2026-11-17T21:50:00+00:00").timestamp()),
                    ("اختبار الظل", datetime.fromisoformat("2026-11-19T06:15:00+00:00").timestamp())]
            params = await load_params(self.state, self.s)
            fee_usd = await self.state.tx_fee_usd(self.s)
            with ProcessPoolExecutor(max_workers=1) as ex:
                r = await asyncio.get_running_loop().run_in_executor(
                    ex, diagnose, closes, actual, datasets, jup, asdict(params), self.s.MAX_POSITION_USD,
                    fee_usd, bt_kwargs(self.s), eras)
            text = format_diagnose(r)
            logger.info("DIAGNOSE\n" + text)
            if r.get("reconcile"):
                for x in r["reconcile"]["rows"]:
                    logger.info(f"DIAG ROW { {k: v for k, v in x.items() if k != 'mint'} }")
            if send:
                await self.send(text)
            return text
        except Exception:
            logger.exception("diagnose failed")
            return None

    async def cmd_finetest(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Research only: the strategy on 5-minute candles vs the hourly models."""
        if not self.db.ready:
            await self._reply(update, "قاعدة البيانات غير متصلة.")
            return
        if not self._guard("finetest"):
            await self._reply(update, "⏳ اختبار 5 دقائق يعمل بالفعل.")
            return
        await self._reply(update, "⏳ أختبر الاستراتيجية على شموع 5 دقائق… (دقائق)")
        self._spawn(self.fine_job())

    async def cmd_flow(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        flow = getattr(self, "flow", None)
        if not flow or not self.db.ready:
            await self._reply(update, "جمع البيانات غير متاح الآن.")
            return
        await self._reply(update, await flow.flow_report())

    async def cmd_market(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        market = getattr(self, "market", None)
        if not market or not self.db.ready:
            await self._reply(update, "التقرير غير متاح الآن.")
            return
        if not self._guard("market"):
            await self._reply(update, "⏳ التقرير قيد الإعداد.")
            return
        await self._reply(update, "⏳ أجهّز تقرير السوق وفرص البوت…")

        async def job():
            try:
                movers, opps = await market.run()
                await self.send(movers)
                await self.send(opps)
                launches = getattr(self, "launches", None)
                if launches:
                    await self.send(await launches.report(getattr(self, "sniper", None)))
            except Exception as e:
                logger.exception("market report failed")
                await self.send(f"❌ فشل تقرير السوق: {escape(str(e))[:300]}")
            finally:
                self._busy.discard("market")
        self._spawn(job())

    async def cmd_wallets(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        flow = getattr(self, "flow", None)
        if not flow or not self.db.ready:
            await self._reply(update, "جمع البيانات غير متاح الآن.")
            return
        from src.analysis.flow import format_wallets
        await self._reply(update, format_wallets(await self.db.smart_wallets(), flow.birdeye_note()))

    async def cmd_finegrid(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self.db.ready:
            await self._reply(update, "قاعدة البيانات غير متصلة.")
            return
        if not self._guard("finegrid"):
            await self._reply(update, "⏳ بحث الإعدادات يعمل بالفعل.")
            return
        await self._reply(update, "⏳ أجرب 324 تركيبة على شموع 5 دقائق… (عدة دقائق)")
        self._spawn(self.fine_job(grid=True))

    async def _fine_datasets(self, research: str = "exclude") -> list[tuple]:
        """research: "exclude" (default: the coins the strategy can trade), "only" (the 12-10
        research coins: 30-50k$ liquidity / concentrated holders) or "all"."""
        import json
        reg = json.loads(await self.state.get_meta("research_pools") or "{}")
        datasets = []
        liqs = {p["pool"]: p["liquidity_usd"] for p in await self.db.tracked_pools(min_candles=1)}
        for pool in await self.db.fine_pools():
            if (research == "exclude" and pool in reg) or (research == "only" and pool not in reg):
                continue
            fine = await self.db.load_fine(pool)
            if len(fine) < 500:
                continue
            hourly = await self.db.load_candles(pool)
            datasets.append((pool, [tuple(c) for c in hourly], [tuple(c) for c in fine],
                             float(liqs.get(pool) or 100_000)))
        return datasets

    async def cmd_factors(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self.db.ready:
            await self._reply(update, "قاعدة البيانات غير متصلة.")
            return
        if not self._guard("factors"):
            await self._reply(update, "⏳ التحليل يعمل بالفعل.")
            return
        await self._reply(update, "⏳ أحلل عوامل الصفقات الرابحة… (دقائق)")
        self._spawn(self.factors_job())

    async def factors_job(self, filters: bool = False) -> str | None:
        from src.analysis.variants import factor_analysis, filter_models, format_factors, format_filters
        try:
            datasets = await self._fine_datasets()
            params = await load_params(self.state, self.s)
            fee_usd = await self.state.tx_fee_usd(self.s)
            with ProcessPoolExecutor(max_workers=1) as ex:
                res = await asyncio.get_running_loop().run_in_executor(
                    ex, filter_models if filters else factor_analysis, datasets, asdict(params),
                    self.s.MAX_POSITION_USD, fee_usd, bt_kwargs(self.s))
            text_out = format_filters(res) if filters else format_factors(res)
            logger.info("FACTORS\n" + text_out)
            await self.send(text_out)
            return text_out
        except Exception as e:
            logger.exception("factors failed")
            await self.send(f"❌ فشل التحليل: {escape(str(e))[:300]}")
            return None
        finally:
            self._busy.discard("factors")

    async def cmd_signals(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self.db.ready:
            await self._reply(update, "قاعدة البيانات غير متصلة.")
            return
        if not self._guard("factors"):
            await self._reply(update, "⏳ تحليل آخر يعمل بالفعل.")
            return
        await self._reply(update, "⏳ أختبر إشارات الدخول (التدفق، المحافظ الذكية، الملاك، السوق)… (دقائق)")
        self._spawn(self.signals_job())

    async def launch_test_job(self) -> str | None:
        """2026-12-15: back-test sniping on the recorded launches (entry at first sight, exits on the
        5-min Jupiter prices), costs 3% and 6% per side."""
        from src.analysis.launchtest import format_launch_study, launch_study
        try:
            launches = await self.db.launches_all()
            prices = {}
            for L in launches:
                prices[L["mint"]] = await self.db.jup_series(L["mint"], int(L["first_seen"]) - 60)
            loop = asyncio.get_running_loop()
            texts = []
            with ProcessPoolExecutor(max_workers=1) as ex:
                for cost in (0.03, 0.06):
                    res = await loop.run_in_executor(ex, launch_study, launches, prices, cost)
                    texts.append(format_launch_study(res))
            for t in texts:
                logger.info("LAUNCHTEST\n" + t)
                await self.send(t)
            return texts[0]
        except Exception as e:
            logger.exception("launch test failed")
            await self.send(f"❌ فشل التحليل: {escape(str(e))[:300]}")
            return None

    async def missed_replay_job(self, hours: int = 72) -> str | None:
        """2026-12-10: replay the monitor on 1-min Jupiter prices for the watched coins (why did
        Rings rise without a buy?) + fixed wave threshold vs a band (enter 25%, leave below X)."""
        from src.analysis.replay import format_replay, replay_coin
        from src.analysis.variants import band_models, format_filters
        try:
            now = int(time.time())
            start = now - hours * 3600
            pools = {}
            for t in await self.db.tracked_pools(min_candles=100):
                pools.setdefault(t["mint"], t)
            watch = await self.state.get_watchlist()
            buys: dict[str, list[int]] = {}
            from datetime import datetime, timezone
            for t in await self.db.trades_since(datetime.fromtimestamp(start, tz=timezone.utc)):
                if str(t.get("side")).upper() == "BUY" and t.get("mode") == "paper":
                    buys.setdefault(t["mint"], []).append(t)
            mints = list(dict.fromkeys(list(watch) + list(buys)))
            params = asdict(await load_params(self.state, self.s))
            fee = await self.state.tx_fee_usd(self.s)
            parts = [f"🔍 <b>إعادة تشغيل المراقبة على أسعار الدقيقة (آخر {hours} ساعة)</b> — لماذا صعدت عملات "
                     "دون شراء؟ (تقريب: البوت يقرأ السعر كل ثانيتين، والإعادة كل دقيقة)"]
            loop = asyncio.get_running_loop()
            with ProcessPoolExecutor(max_workers=1) as ex:
                for m in mints:
                    t = dict(pools.get(m) or {})
                    w = watch.get(m) or {}
                    if w.get("pool"):           # the pool the bot actually trades (shadow uses it)
                        t.update(pool=w["pool"], liquidity_usd=w.get("liquidity") or t.get("liquidity_usd"))
                    if not t.get("pool"):
                        continue
                    raw = [tuple(c) for c in await self.db.load_candles(t["pool"], start - 60 * 86400)]
                    prices = await self.db.jup_series(m, start)
                    if len(raw) < 120 or not prices:
                        continue
                    res = await loop.run_in_executor(
                        ex, replay_coin, raw, float(t.get("liquidity_usd") or 0), prices, params,
                        self.s.MAX_POSITION_USD, fee, bt_kwargs(self.s), start, now, self.s.BOUNCE_CONFIRM_PCT,
                        getattr(self.s, "MAX_DROP_48H", 0.0))
                    sym = (watch.get(m) or {}).get("symbol") or t.get("symbol") or m[:4]
                    parts.append(format_replay(escape(sym), res, buys.get(m, [])))
            text_a = "\n\n".join(parts)
            logger.info("REPLAY\n" + text_a)
            await self.send(text_a)
            datasets = await self._fine_datasets()
            with ProcessPoolExecutor(max_workers=1) as ex:
                res = await loop.run_in_executor(ex, band_models, datasets, params, self.s.MAX_POSITION_USD,
                                                 fee, bt_kwargs(self.s))
            text_b = format_filters(res, "حد الموجات: ثابت أم نطاق (دخول/خروج)؟")
            logger.info("BANDS\n" + text_b)
            await self.send(text_b)
            return text_a
        except Exception as e:
            logger.exception("missed replay failed")
            await self.send(f"❌ فشل التحليل: {escape(str(e))[:300]}")
            return None

    async def signals_job(self) -> str | None:
        """2026-12-07 review: entry gates from flow / smart wallets / holders / market on the
        honest 5-min model, plus a summary of the paper trades since the waves >= 25% filter."""
        from src.analysis.signals import format_signals, signal_study
        try:
            mints = {p["pool"]: p["mint"] for p in await self.db.tracked_pools(min_candles=1)}
            base = await self._fine_datasets()
            datasets, flows, holders = [], {}, {}
            for pool, hraw, fraw, liq in base:
                mint = mints.get(pool, "")
                datasets.append((pool, mint, hraw, fraw, liq))
                tr = await self.db.load_trades(pool)
                if tr:
                    flows[pool] = [(int(t["ts"]), t["kind"], float(t["usd"] or 0), t["trader"]) for t in tr]
                if mint:
                    hs = await self.db.holders_series(mint)
                    if hs:
                        holders[mint] = [(int(a), int(b)) for a, b in hs if b]
            # wallets that trade exactly the same set of our coins count as one entity
            entity = {}
            for w in await self.db.smart_wallets(min_coins=1):
                coins = frozenset((w.get("symbols") or "").split(","))
                entity[w["wallet"]] = coins if len(coins) >= 2 else w["wallet"]
            params = await load_params(self.state, self.s)
            fee_usd = await self.state.tx_fee_usd(self.s)
            with ProcessPoolExecutor(max_workers=1) as ex:
                res = await asyncio.get_running_loop().run_in_executor(
                    ex, signal_study, datasets, asdict(params), self.s.MAX_POSITION_USD, fee_usd,
                    bt_kwargs(self.s), flows, holders, entity)
            text_out = format_signals(res)
            logger.info("SIGNALS\n" + text_out)
            await self.send(text_out)
            summary = await self._paper_since_filter()
            logger.info("PAPER SINCE FILTER\n" + summary)
            await self.send(summary)
            return text_out
        except Exception as e:
            logger.exception("signals failed")
            await self.send(f"❌ فشل التحليل: {escape(str(e))[:300]}")
            return None
        finally:
            self._busy.discard("factors")

    async def _paper_since_filter(self) -> str:
        from datetime import datetime, timezone
        since = datetime(2026, 12, 1, 12, 30, tzinfo=timezone.utc)
        rows = [t for t in await self.db.trades_since(since) if t.get("mode") == "paper"]
        movers = set(await self.db.recent_movers(30, 0))
        per: dict[str, dict] = {}
        for t in rows:
            c = per.setdefault(t["mint"], {"sym": t.get("symbol") or t["mint"][:4], "buys": 0, "pnl": 0.0})
            if str(t.get("side")).upper() == "BUY":
                c["buys"] += 1
            else:
                c["pnl"] += float(t.get("pnl_usd") or 0)
        groups = {"من تقرير السوق": [], "من المسح العادي": []}
        for m, c in per.items():
            groups["من تقرير السوق" if m in movers else "من المسح العادي"].append(c)
        L = ["📝 <b>الصفقات الورقية منذ فلتر الموجات ≥ 25% (01/12 12:30 UTC)</b>"]
        for g, cs in groups.items():
            if cs:
                L.append(f"• {g}: {sum(c['buys'] for c in cs)} صفقة · صافي {sum(c['pnl'] for c in cs):+.2f}$ — "
                         + "، ".join(f"{escape(c['sym'])} {c['pnl']:+.2f}$ ({c['buys']})"
                                    for c in sorted(cs, key=lambda c: -c['pnl'])))
        L.append(f"المجموع: {sum(c['buys'] for c in per.values())} صفقة · "
                 f"صافي {sum(c['pnl'] for c in per.values()):+.2f}$")
        return "\n".join(L)

    async def cmd_rise(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self.db.ready:
            await self._reply(update, "قاعدة البيانات غير متصلة.")
            return
        await self._reply(update, "⏳ أحسب ارتفاع العملات بعد كل صفقة…")
        self._spawn(self.rise_job())

    async def rise_job(self) -> str | None:
        from src.analysis.excursion import excursion, format_excursions, group_positions
        try:
            positions = group_positions(await self.db.all_trades())
            pools = {}
            for p in await self.db.tracked_pools(min_candles=1):
                pools.setdefault(p["mint"], p["pool"])
            rows = []
            for pos in positions:
                pool = pools.get(pos["mint"])
                if not pool:
                    continue
                since = int(pos["opened"]) - 600
                cs = await self.db.load_fine(pool, since) or await self.db.load_candles(pool, since - 3600)
                ex = excursion(pos, [(c.ts, c.o, c.h, c.l, c.c) for c in cs])
                if ex:
                    rows.append(ex)
            text_out = format_excursions(rows, len(positions))
            logger.info("RISE\n" + text_out)
            await self.send(text_out)
            return text_out
        except Exception as e:
            logger.exception("rise failed")
            await self.send(f"❌ فشل الحساب: {escape(str(e))[:300]}")
            return None

    async def cmd_variants(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self.db.ready:
            await self._reply(update, "قاعدة البيانات غير متصلة.")
            return
        if not self._guard("variants"):
            await self._reply(update, "⏳ التجارب تعمل بالفعل.")
            return
        await self._reply(update, "⏳ أجرب الأفكار المختلفة على شموع 5 دقائق… (دقائق)")
        self._spawn(self.variants_job())

    async def variants_job(self, tp: bool = False) -> str | None:
        from src.analysis.variants import format_variants, variant_models, variant_models_tp
        try:
            datasets = await self._fine_datasets()
            params = await load_params(self.state, self.s)
            fee_usd = await self.state.tx_fee_usd(self.s)
            with ProcessPoolExecutor(max_workers=1) as ex:
                res = await asyncio.get_running_loop().run_in_executor(
                    ex, variant_models_tp if tp else variant_models, datasets, asdict(params),
                    self.s.MAX_POSITION_USD, fee_usd, bt_kwargs(self.s))
            text_out = format_variants(res, "هدف ثابت قريب مقابل الهدف الحالي (شموع 5 دقائق)" if tp
                                       else "تجارب أفكار مختلفة على شموع 5 دقائق")
            logger.info("VARIANTS\n" + text_out)
            await self.send(text_out)
            return text_out
        except Exception as e:
            logger.exception("variants failed")
            await self.send(f"❌ فشلت التجارب: {escape(str(e))[:300]}")
            return None
        finally:
            self._busy.discard("variants")

    async def fine_job(self, grid: bool = False) -> str | None:
        from src.analysis.finetest import fine_grid, fine_models, format_fine_grid, format_fine_models
        busy = "finegrid" if grid else "finetest"
        try:
            datasets = await self._fine_datasets()
            params = await load_params(self.state, self.s)
            fee_usd = await self.state.tx_fee_usd(self.s)
            fn, fmt = (fine_grid, format_fine_grid) if grid else (fine_models, format_fine_models)
            with ProcessPoolExecutor(max_workers=1) as ex:
                res = await asyncio.get_running_loop().run_in_executor(
                    ex, fn, datasets, asdict(params), self.s.MAX_POSITION_USD, fee_usd, bt_kwargs(self.s))
            text_out = fmt(res)
            logger.info(busy.upper() + "\n" + text_out)
            await self.send(text_out)
            return text_out
        except Exception as e:
            logger.exception("fine test failed")
            await self.send(f"❌ فشل اختبار 5 دقائق: {escape(str(e))[:300]}")
            return None
        finally:
            self._busy.discard(busy)

    async def cmd_whatif(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Research only: back-test with / without the downtrend and lower-lows filters."""
        if not self._guard("whatif"):
            await self._reply(update, "⏳ تحليل /whatif يعمل بالفعل.")
            return
        text = " ".join(context.args or [])
        if text:
            await self._reply(update, "⏳ أختبر العملة بالقواعد الحالية وبدون فلتر الاتجاه…")
        elif not self.db.ready:
            self._busy.discard("whatif")
            await self._reply(update, "قاعدة البيانات غير متصلة.")
            return
        else:
            await self._reply(update, "⏳ أختبر كل العملات المخزنة بالقواعد الحالية وبدون فلتر الاتجاه (قد يستغرق دقائق)…")
        self._spawn(self.whatif_job(text))

    async def whatif_job(self, text: str = "") -> str | None:
        from src.analysis.regime import coin_gate_models, format_gate_models, gate_models
        try:
            params = await load_params(self.state, self.s)
            fee_usd = await self.state.tx_fee_usd(self.s)
            loop = asyncio.get_running_loop()
            if text:
                mint = await self.scanner.resolve_mint(text)
                if not mint:
                    await self.send("لم أجد عنوان عملة صالحاً في الرسالة.")
                    return None
                pools = await self.scanner.gecko.best_pools([mint])
                if mint not in pools:
                    await self.send(f"❌ لا يوجد مجمع سيولة مدعوم لهذه العملة\n<code>{mint}</code>")
                    return None
                pool = pools[mint]
                candles = await self.scanner.get_candles(pool)
                with ProcessPoolExecutor(max_workers=1) as ex:
                    rows = await loop.run_in_executor(
                        ex, coin_gate_models, [tuple(c) for c in candles], pool.liquidity_usd, asdict(params),
                        self.s.MAX_POSITION_USD, fee_usd, bt_kwargs(self.s))
                days = rows[0]["days"] if rows else 0
                title = (f"🔬 <b>{escape(pool.symbol)}</b>: ماذا لو ألغينا فلتر الاتجاه؟ "
                         f"(الاختبار الواقعي، {days:.0f} يوم، A = النصف الأول، B = الثاني)")
                text_out = format_gate_models(rows, title)
                text_out += ("\nℹ️ تحليل فقط: قواعد التداول لم تتغير. فلاتر السيولة والأمان تبقى كما هي، "
                             "وعملة واحدة ليست دليلاً كافياً لتغيير القاعدة (انظر /whatif بدون عنوان).")
            else:
                pools = await self.db.tracked_pools(min_candles=300)
                datasets = []
                for p in pools:
                    cs = await self.db.load_candles(p["pool"])
                    datasets.append((p["pool"], [tuple(c) for c in cs], float(p["liquidity_usd"] or 100_000)))
                with ProcessPoolExecutor(max_workers=1) as ex:
                    rows = await loop.run_in_executor(
                        ex, gate_models, datasets, asdict(params), self.s.MAX_POSITION_USD, fee_usd, bt_kwargs(self.s))
                text_out = format_gate_models(
                    rows, f"🔬 <b>ماذا لو ألغينا فلتر الاتجاه؟</b> (الاختبار الواقعي، {len(datasets)} مجمع مخزن، "
                          "A/B حسب المجمع)")
                text_out += ("\nℹ️ تحليل فقط: قواعد التداول لم تتغير. أي تغيير يحتاج تحسناً ≥ 10% في B "
                             "وعدم التراجع في A.")
            logger.info("WHATIF\n" + text_out)
            await self.send(text_out)
            return text_out
        except Exception as e:
            logger.exception("whatif failed")
            await self.send(f"❌ فشل التحليل: {escape(str(e))[:300]}")
            return None
        finally:
            self._busy.discard("whatif")

    async def entry_mode_job(self) -> str | None:
        """Research: entry inside the hour (current) vs at the hourly close (live == back-test)."""
        from src.analysis.regime import entry_mode_models, format_gate_models
        try:
            pools = await self.db.tracked_pools(min_candles=300)
            datasets = []
            for p in pools:
                cs = await self.db.load_candles(p["pool"])
                datasets.append((p["pool"], [tuple(c) for c in cs], float(p["liquidity_usd"] or 100_000)))
            params = await load_params(self.state, self.s)
            fee_usd = await self.state.tx_fee_usd(self.s)
            with ProcessPoolExecutor(max_workers=1) as ex:
                rows = await asyncio.get_running_loop().run_in_executor(
                    ex, entry_mode_models, datasets, asdict(params), self.s.MAX_POSITION_USD, fee_usd,
                    bt_kwargs(self.s))
            text_out = format_gate_models(
                rows, f"🔬 <b>توقيت الدخول</b>: داخل الساعة أم عند إغلاقها؟ (الاختبار الواقعي، "
                      f"{len(datasets)} مجمع مخزن، A/B حسب المجمع)")
            text_out += ("\nℹ️ الدخول عند الإغلاق يمكن للبوت تطبيقه حرفياً من نفس الشمعة، "
                         "فتتطابق صفقاته مع الاختبار.")
            logger.info("ENTRYMODE\n" + text_out)
            await self.send(text_out)
            return text_out
        except Exception as e:
            logger.exception("entry mode research failed")
            await self.send(f"❌ فشل التحليل: {escape(str(e))[:300]}")
            return None
        finally:
            self._busy.discard("entrymode")

    async def cooldown_job(self) -> str | None:
        from src.analysis.regime import cooldown_models, format_cooldown_models
        try:
            pools = await self.db.tracked_pools(min_candles=300)
            datasets = []
            for p in pools:
                candles = await self.db.load_candles(p["pool"])
                datasets.append((p["pool"], [tuple(c) for c in candles], float(p["liquidity_usd"] or 100_000)))
            params = await load_params(self.state, self.s)
            fee_usd = await self.state.tx_fee_usd(self.s)
            with ProcessPoolExecutor(max_workers=1) as ex:
                rows = await asyncio.get_running_loop().run_in_executor(
                    ex, cooldown_models, datasets, asdict(params), self.s.MAX_POSITION_USD, fee_usd, bt_kwargs(self.s))
            text = format_cooldown_models(rows)
            logger.info("COOLDOWN MODELS\n" + text)
            await self.send(text)
            return text
        except Exception:
            logger.exception("cooldown models failed")
            return None

    async def missed_job(self, send: bool = True, since_dt=None) -> str | None:
        from datetime import datetime, timedelta, timezone

        from src.analysis.diagnose import format_missed, missed_opportunities
        try:
            since_dt = since_dt or datetime(2026, 11, 19, 6, 15, tzinfo=timezone.utc)
            datasets = await self._datasets_by_mint(None)
            symbols = {p["mint"]: p.get("symbol") for p in await self.db.tracked_pools(min_candles=100)}
            analyses = await self.db.analyses_since(since_dt - timedelta(days=1))
            ours = await self._actual_paper_trades()
            params = await load_params(self.state, self.s)
            fee_usd = await self.state.tx_fee_usd(self.s)
            with ProcessPoolExecutor(max_workers=1) as ex:
                m = await asyncio.get_running_loop().run_in_executor(
                    ex, missed_opportunities, datasets, symbols, analyses, ours, params,
                    self.s.MAX_POSITION_USD, fee_usd, bt_kwargs(self.s), since_dt.timestamp(), self.s.MIN_SCORE)
            text = format_missed(m)
            logger.info("MISSED\n" + text)
            if send:
                await self.send(text)
            return text
        except Exception:
            logger.exception("missed job failed")
            return None

    async def reconcile_job(self, send: bool = True) -> str | None:
        from src.analysis.reconcile import format_reconcile, reconcile
        try:
            actual = await self._actual_paper_trades()
            datasets = await self._datasets_by_mint({a["mint"] for a in actual})
            params = await load_params(self.state, self.s)
            fee_usd = await self.state.tx_fee_usd(self.s)
            loop = asyncio.get_running_loop()
            with ProcessPoolExecutor(max_workers=1) as ex:
                result = await loop.run_in_executor(ex, reconcile, actual, datasets, asdict(params),
                                                    self.s.MAX_POSITION_USD, fee_usd, bt_kwargs(self.s))
            text = format_reconcile(result)
            logger.info("RECONCILE REPORT\n" + text)
            for r in result["rows"]:
                logger.info(f"RECONCILE ROW { {k: v for k, v in r.items() if k != 'mint'} }")
            if send:
                await self.send(text)
            return text
        except Exception as e:
            logger.exception("reconcile failed")
            if send:
                await self.send(f"❌ فشلت المطابقة: {escape(str(e))}")
            return None
        finally:
            self._busy.discard("reconcile")

    async def selection_job(self) -> str | None:
        from src.analysis.regime import format_selection, selection_test
        try:
            pools = await self.db.tracked_pools(min_candles=300)
            datasets = []
            for p in pools:
                candles = await self.db.load_candles(p["pool"])
                datasets.append((p["pool"], [tuple(c) for c in candles], float(p["liquidity_usd"] or 100_000)))
            params = await load_params(self.state, self.s)
            fee_usd = await self.state.tx_fee_usd(self.s)
            with ProcessPoolExecutor(max_workers=1) as ex:
                r = await asyncio.get_running_loop().run_in_executor(
                    ex, selection_test, datasets, asdict(params), self.s.MAX_POSITION_USD, fee_usd, bt_kwargs(self.s))
            text = format_selection(r)
            logger.info("SELECTION TEST\n" + text)
            await self.send(text)
            return text
        except Exception:
            logger.exception("selection test failed")
            return None

    async def exit_job(self) -> str | None:
        from src.analysis.regime import exit_models, format_exit_models
        try:
            pools = await self.db.tracked_pools(min_candles=300)
            datasets = []
            for p in pools:
                candles = await self.db.load_candles(p["pool"])
                datasets.append((p["pool"], [tuple(c) for c in candles], float(p["liquidity_usd"] or 100_000)))
            params = await load_params(self.state, self.s)
            fee_usd = await self.state.tx_fee_usd(self.s)
            with ProcessPoolExecutor(max_workers=1) as ex:
                rows = await asyncio.get_running_loop().run_in_executor(
                    ex, exit_models, datasets, asdict(params), self.s.MAX_POSITION_USD, fee_usd, bt_kwargs(self.s))
            text = format_exit_models(rows)
            logger.info("EXIT MODELS\n" + text)
            await self.send(text)
            return text
        except Exception:
            logger.exception("exit models failed")
            return None

    async def regime_job(self, send: bool = True) -> str | None:
        from src.analysis.regime import analyze, entry_models, format_age, format_entry_models, format_health, format_report
        try:
            pools = await self.db.tracked_pools(min_candles=300)
            datasets = []
            for p in pools:
                candles = await self.db.load_candles(p["pool"])
                datasets.append((p["pool"], [tuple(c) for c in candles], float(p["liquidity_usd"] or 100_000)))
            real = [{"opened_at": r["opened_at"].timestamp() if r.get("opened_at") else 0,
                     "ret": r.get("return_pct") or 0.0, "mode": r.get("mode") or "paper",
                     "symbol": r.get("symbol")}
                    for r in strategy_closes(await self.db.closed_positions())]
            params = await load_params(self.state, self.s)
            fee_usd = await self.state.tx_fee_usd(self.s)
            loop = asyncio.get_running_loop()
            with ProcessPoolExecutor(max_workers=1) as ex:
                result = await loop.run_in_executor(ex, analyze, datasets, asdict(params),
                                                    self.s.MAX_POSITION_USD, fee_usd, real, bt_kwargs(self.s))
            with ProcessPoolExecutor(max_workers=1) as ex:
                models = await loop.run_in_executor(ex, entry_models, datasets, asdict(params),
                                                    self.s.MAX_POSITION_USD, fee_usd)
            text = format_age(result) + "\n\n" + format_health(result) + "\n\n" + format_report(result) + "\n\n" + format_entry_models(models, real)
            logger.info("REGIME REPORT\n" + text)
            for r in result["real"]:
                logger.info(f"REGIME TRADE {r}")
            if send:
                await self.send(text)
            return text
        except Exception as e:
            logger.exception("regime analysis failed")
            if send:
                await self.send(f"❌ فشل التحليل: {escape(str(e))}")
            return None
        finally:
            self._busy.discard("regime")

    async def _optimize_job(self, auto_apply: bool = False):
        try:
            pools = await self.db.tracked_pools(min_candles=400)
            if len(pools) < 10:
                await self.send(f"البيانات غير كافية: {len(pools)} عملة فقط لديها 400+ شمعة. "
                                "شغّل /collect أولاً (أو انتظر عدة مسحات).")
                return
            datasets = []
            for p in pools:
                candles = await self.db.load_candles(p["pool"])
                datasets.append((p["pool"], [tuple(c) for c in candles], float(p["liquidity_usd"] or 100_000)))
            params = await load_params(self.state, self.s)
            started = time.time()
            loop = asyncio.get_running_loop()
            fee_usd = await self.state.tx_fee_usd(self.s)
            with ProcessPoolExecutor(max_workers=1) as ex:
                result = await loop.run_in_executor(ex, optimize, datasets, asdict(params), self.s.MAX_POSITION_USD,
                                                    None, fee_usd, bt_kwargs(self.s))
            await self.state.set_meta("last_opt", json.dumps(result))
            text = self._format_opt(result, time.time() - started)
            if auto_apply and result.get("recommend"):
                chosen = result["top"][result["recommend"] - 1]["params"]
                await self.state.set_param_overrides({k: v for k, v in chosen.items() if k in PARAM_NAMES})
                text += (f"\n\n✅ <b>طُبّق تلقائياً الإعداد #{result['recommend']}</b> (أفضل على النصف B "
                         "الذي لم يُستخدم في الاختيار، وليس أسوأ على A). للتراجع: /resetparams")
            elif auto_apply:
                text += "\n\nℹ️ لا يوجد إعداد أفضل بشكل موثوق من الحالي على الاختبار الواقعي: لم يتغير شيء."
            logger.info("OPTIMIZE RESULT\n" + text)
            await self.send(text)
        except Exception as e:
            logger.exception("optimize failed")
            await self.send(f"❌ فشل التحسين: {escape(str(e))}")
        finally:
            self._busy.discard("optimize")

    @staticmethod
    def _fmt_set(st: dict) -> str:
        if not st["trades"]:
            return "لا صفقات"
        return (f"{st['trades']} صفقة/{st['tokens_traded']} عملة · فوز {st['win_rate']:.0%} · "
                f"متوسط {st['avg_pct']:+.2f}% · مجموع حذر {st.get('total_lcb_pct', 0):+.0f}% · أسوأ {st['worst_pct']:+.1f}%")

    def _format_opt(self, r: dict, secs: float) -> str:
        short = {"zigzag_pct": "zz", "entry_drop_factor": "دخول", "tp1_factor": "هدف1",
                 "tp2_factor": "تشديد", "stop_drop_factor": "وقف", "trail_factor": "تتبع",
                 "time_stop_factor": "وقت×"}
        lines = [
            f"🧪 <b>نتيجة التحسين</b> ({secs:.0f} ث) — {r['configs_tested']} إعداد × {r['tokens']} عملة "
            f"(مجموعة A للاختيار: {r['tokens_a']}، مجموعة B للتحقق: {r['tokens_b']})",
            "",
            "<b>الإعدادات الحالية</b>",
            f"A: {self._fmt_set(r['current']['a'])}",
            f"B: {self._fmt_set(r['current']['b'])}",
        ]
        for i, c in enumerate(r["top"], 1):
            ps = " ".join(f"{short[k]}={c['params'][k]}" for k in short)
            lines += ["", f"<b>#{i}</b> {escape(ps)}", f"A: {self._fmt_set(c['a'])}", f"B: {self._fmt_set(c['b'])}"]
        lines.append("")
        lines.append("<i>«مجموع حذر» = متوسط الصفقة المتحفظ × عدد الفرص: الأهم مع حجم صفقة ثابت.</i>")
        if not r["top"]:
            lines.append("لا يوجد إعداد بعدد صفقات كافٍ. اجمع بيانات أكثر بـ /collect.")
        elif r["recommend"]:
            n = r["recommend"]
            lines.append(f"✅ الإعداد #{n} أفضل من الحالي بوضوح: 10%+ على المجموعة B التي لم يُختر عليها، "
                         f"وليس أسوأ على المجموعة A. يمكنك تطبيقه بـ <code>/apply {n}</code>")
        elif r["current"]["b"]["avg_pct"] > 0:
            lines.append("👍 أبقِ الإعدادات الحالية: لا يوجد إعداد يتفوق عليها بوضوح على المجموعة B.")
        else:
            lines.append("⚠️ لا أنصح بالتطبيق: لم يثبت أي إعداد ربحيته على عدد كافٍ من عملات المجموعة B.")
        return "\n".join(lines)

    async def cmd_apply(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        raw = await self.state.get_meta("last_opt")
        if not raw:
            await self._reply(update, "لا توجد نتائج تحسين. شغّل /optimize أولاً.")
            return
        r = json.loads(raw)
        try:
            idx = int(context.args[0]) if context.args else 1
            chosen = r["top"][idx - 1]["params"]
        except (ValueError, IndexError):
            await self._reply(update, f"اختر رقماً بين 1 و{len(r['top'])}.")
            return
        await self.state.set_param_overrides({k: v for k, v in chosen.items() if k in PARAM_NAMES})
        await self._reply(update, f"✅ طُبّق الإعداد #{idx}. سيستخدمه مراقب الأسعار فوراً والمسح القادم. "
                                  "للتراجع: /resetparams")

    async def cmd_params(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        p = await load_params(self.state, self.s)
        ov = await self.state.get_param_overrides()
        lines = ["⚙️ <b>إعدادات الاستراتيجية</b>"]
        for k, v in asdict(p).items():
            lines.append(f"{k} = {v}{' (مخصّص)' if k in ov else ''}")
        await self._reply(update, "\n".join(lines))

    async def cmd_resetparams(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self.state.set_param_overrides(None)
        await self._reply(update, "↩️ عادت الإعدادات إلى القيم الافتراضية.")

    # ------------------------------------------------------------ live trading
    async def _need_live(self, update) -> bool:
        if self.live:
            return True
        await self._reply(update, "التداول الحقيقي غير مهيأ: يحتاج WALLET_PRIVATE_KEY وSOLANA_RPC_URL وJUPITER_API_KEY في Railway.")
        return False

    async def cmd_wallet(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await self._need_live(update):
            return
        w = self.live.wallet
        host = w.rpc_url.split("//")[-1].split("/")[0].split("?")[0]
        lines = ["💼 <b>المحفظة</b>", f"<code>{w.address}</code>",
                 f"(العنوان مشتق من WALLET_PRIVATE_KEY) · RPC: {escape(host)}"]
        try:
            lam = await w.sol_balance()
            sol = lam / 1e9
            logger.info(f"wallet {w.address} balance {lam} lamports")
            lines.append(f"الرصيد: <b>{sol:.5f} SOL</b> ({lam:,} lamports) ≈ {sol * self.live.sol_usd:,.2f}$")
            lines.append(f"المتاح للتداول بعد الاحتياطي ({self.s.LIVE_SOL_RESERVE} SOL): "
                         f"{max(0, sol - self.s.LIVE_SOL_RESERVE):.4f} SOL")
            if lam == 0:
                info = await w.rpc("getAccountInfo", [w.address, {"encoding": "base64"}])
                exists = bool(info and info.get("value"))
                lines.append("⚠️ الرصيد صفر على الشبكة الرئيسية" + (" (الحساب موجود)" if exists else
                             " والحساب غير موجود على السلسلة إطلاقاً: لم يصل إليه أي تحويل. "
                             "تأكد أن هذا هو العنوان الذي شحنته."))
        except Exception as e:
            logger.exception("wallet balance failed")
            lines.append(f"❌ تعذّرت قراءة الرصيد: <code>{escape(type(e).__name__)}: {escape(str(e))[:300]}</code>")
        lines.append(f"التداول الحقيقي: <b>{'يعمل' if await self.state.live_enabled() else 'متوقف'}</b>")
        lines.append(f"🔗 https://solscan.io/account/{w.address}")
        await self._reply(update, "\n".join(lines))

    async def cmd_live(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await self._need_live(update):
            return
        arg = (context.args[0].lower() if context.args else "")
        if arg == "auto":
            await self.autopilot.enable()
            status = await self.autopilot.evaluate()
            await self._reply(update, (
                "🤖 <b>الوضع التلقائي مفعّل</b>: البوت يقرر متى يبدأ التداول الحقيقي ومتى يوقفه.\n"
                f"• يبدأ: الصحة > {self.s.AUTO_START_HEALTH:+.0f}% و متوسط آخر {self.s.AUTO_START_PAPER_N} صفقات ورقية > {self.s.AUTO_START_PAPER_AVG:+.0f}%\n"
                f"• يتوقف: الصحة ≤ {self.s.AUTO_STOP_HEALTH:+.1f}% أو متوسط آخر {self.s.AUTO_STOP_PAPER_N} صفقات ورقية سالب، أو حد الخسارة اليومي\n"
                f"• طوارئ: خسارة {self.s.AUTO_KILL_USD:.0f}$ من أعلى نقطة ← توقف نهائي حتى تعيده أنت\n"
                f"• لا إعادة تشغيل قبل {self.s.AUTO_MIN_SWITCH_H:.0f} ساعة من آخر تبديل\n\n"
                f"الحالة الآن: {status}\nللإلغاء: /live off"))
            return
        if self.autopilot:
            await self.autopilot.disable()          # any manual command takes over
        if arg == "off":
            await self.state.set_live_enabled(False)
            await self._reply(update, "⏹ أُوقف فتح صفقات حقيقية جديدة. المراكز الحقيقية المفتوحة تُدار حتى الخروج (أو /stop لبيعها الآن).")
            return
        if arg not in ("on", "force"):
            await self._reply(update, "الاستخدام: <code>/live auto</code> أو <code>/live on</code> أو <code>/live off</code>")
            return
        closed = strategy_closes(await self.db.closed_positions())
        paper = [r for r in closed if (r.get("mode") or "paper") == "paper"]
        pnl = sum(r["pnl_usd"] or 0 for r in paper)
        ok = len(paper) >= self.s.LIVE_MIN_PAPER_TRADES and pnl > 0
        if not ok and arg != "force":
            await self._reply(update, (
                f"🔒 الشرط المتفق عليه لم يتحقق بعد: {len(paper)}/{self.s.LIVE_MIN_PAPER_TRADES} صفقة ورقية مغلقة، "
                f"صافي {pnl:+.2f}$ (يجب أن يكون موجباً).\n"
                "إذا كنت تريد التشغيل رغم ذلك وتقبل المخاطرة: <code>/live force</code>"))
            return
        await self.state.set_live_enabled(True)
        await self._reply(update, (
            f"💰 <b>التداول الحقيقي يعمل</b>{' (تجاوز الشرط بقرارك)' if not ok else ''}\n"
            f"صفقة {self.s.LIVE_POSITION_USD:.0f}$ · حتى {self.s.LIVE_MAX_OPEN_POSITIONS} مراكز · "
            f"حد خسارة يومي {self.s.LIVE_DAILY_LOSS_USD:.0f}$ · احتياطي {self.s.LIVE_SOL_RESERVE} SOL\n"
            "الورقي مستمر بالتوازي للمقارنة. للطوارئ: /stop"))

    async def cmd_livetest(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await self._need_live(update):
            return
        if not self._guard("livetest"):
            await self._reply(update, "⏳ الاختبار يعمل بالفعل.")
            return
        await self._reply(update, "🧪 اختبار حقيقي: شراء USDC بـ 2$ من SOL ثم بيعه بالكامل وإغلاق الحساب… (حوالي دقيقة)")

        async def job():
            try:
                await self.send("✅ <b>نجح الاختبار الحقيقي</b>\n" + escape(await self.live.self_test(2.0)))
            except Exception as e:
                logger.exception("live self-test failed")
                await self.send(f"❌ فشل الاختبار الحقيقي: {escape(str(e))[:500]}")
            finally:
                self._busy.discard("livetest")
        self._spawn(job())

    async def cmd_stop(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await self._need_live(update):
            return
        await self.state.set_live_enabled(False)
        if self.autopilot:
            await self.autopilot.disable()
        await self._reply(update, "🛑 أُوقف التداول الحقيقي. جارٍ بيع كل المراكز الحقيقية…")
        n = await self.monitor.close_all("إيقاف طوارئ", book="live")
        left = await self.state.get_positions("live")
        await self._reply(update, f"بيع {n} مركز." + (f" ⚠️ بقي {len(left)} لم يُبع، سأعيد المحاولة تلقائياً." if left else ""))

    async def cmd_ban(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        from src.analysis.scanner import extract_address
        args = context.args or []
        mint = extract_address(" ".join(a for a in args if not a.replace(".", "").isdigit()))
        hours = next((float(a) for a in args if a.replace(".", "").isdigit()), 72.0)
        if not mint:
            await self._reply(update, "الاستخدام: <code>/ban عنوان_العملة 72</code> (الساعات اختيارية، الافتراضي 72)")
            return
        await self.state.set_cooldown(mint, hours)
        held = mint in await self.state.held_mints()
        if not held:
            await self.state.remove_watch_item(mint)
        await self._reply(update, f"🚫 مُنعت العملة {hours:.0f} ساعة: لن يشتريها البوت ولن تدخل المراقبة."
                                  + (" عليها مركز مفتوح وسيُدار حتى الخروج." if held else ""))

    async def cmd_unban(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        from src.analysis.scanner import extract_address
        mint = extract_address(" ".join(context.args or []))
        if not mint:
            await self._reply(update, "الاستخدام: <code>/unban عنوان_العملة</code>")
            return
        await self.state.r.delete(f"fb:cooldown:{mint}")
        await self._reply(update, "✅ رُفع المنع. ستعود للمراقبة في المسح القادم إذا اجتازت الفلاتر.")
