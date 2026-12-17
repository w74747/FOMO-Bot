"""Wave Bot entry point: health server + Telegram + scanner loop + price monitor."""
import asyncio
import signal
import sys
import time

from aiohttp import web
from loguru import logger

from src.analysis.scanner import Scanner
from src.bot.report import build_report
from src.bot.controller import TelegramController
from src.config import settings
from src.core.database import Database
from src.core.state import StateManager
from src.data.geckoterminal import GeckoClient
from src.data.http import Http
from src.data.jupiter import JupiterClient
from src.data.safety import SafetyChecker
from src.trading.broker import PaperBroker
from src.trading.live import LiveBroker
from src.trading.wallet import SolanaWallet
from src.trading.monitor import Monitor

logger.remove()
logger.add(sys.stdout, level=settings.LOG_LEVEL.upper())


async def scanner_loop(scanner: Scanner, state: StateManager):
    """Run a scan on start-up (unless one ran recently), then every SCAN_INTERVAL_MIN."""
    interval = settings.SCAN_INTERVAL_MIN * 60
    while True:
        last = await state.get_meta("last_scan")
        since = time.time() - int(last) if last else interval
        if since >= interval:
            try:
                await scanner.run()
            except Exception as e:
                logger.exception(f"scan failed: {e}")
            await asyncio.sleep(interval)
        else:
            await asyncio.sleep(interval - since)


async def daily_report_loop(db, state, notify, equity=None):
    """Send the performance report once a day at DAILY_REPORT_HOUR_UTC."""
    from datetime import datetime, timedelta, timezone
    while True:
        now = datetime.now(timezone.utc)
        nxt = now.replace(hour=settings.DAILY_REPORT_HOUR_UTC, minute=0, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        await asyncio.sleep((nxt - now).total_seconds())
        try:
            await notify(await build_report(db, state, settings, equity=equity))
        except Exception as e:
            logger.exception(f"daily report failed: {e}")


async def start_health_server(monitor: Monitor) -> web.AppRunner:
    async def health(_request):
        return web.json_response({"ok": True, "mode": settings.TRADING_MODE,
                                  "last_tick_age": round(time.time() - monitor.last_tick) if monitor.last_tick else None})

    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", settings.PORT).start()
    logger.info(f"Health server on port {settings.PORT}")
    return runner


async def main():
    logger.info(f"Starting Wave Bot (mode={settings.TRADING_MODE})")
    if settings.TRADING_MODE == "live":
        logger.warning("TRADING_MODE=live requested, but live execution is not implemented yet: running PAPER.")

    http = Http()
    state = StateManager(settings.REDIS_URL)
    db = Database(settings.DATABASE_URL)
    await db.connect()

    tg = TelegramController(settings.TELEGRAM_BOT_TOKEN, settings.ALLOWED_ADMIN_CHAT_ID, settings)
    gecko = GeckoClient(http, settings.GECKO_CALLS_PER_MIN, settings.COINGECKO_DEMO_API_KEY,
                        pro_key=settings.COINGECKO_PRO_API_KEY)
    logger.info(f"gecko: {'paid CoinGecko key' if gecko.paid else 'demo key' if settings.COINGECKO_DEMO_API_KEY else 'keyless'}"
                f"{'' if gecko.paid else ' -> research loops (pool trades, 5-min candles) off'}")
    jupiter = JupiterClient(http, settings.JUPITER_API_KEY, settings.JUPITER_RPM, settings.JUPITER_SCAN_RESERVE)
    from src.analysis.flow import FlowCollector
    from src.data.birdeye import BirdeyeClient
    birdeye = BirdeyeClient(http, settings.BIRDEYE_API_KEY if settings.BIRDEYE_SMART else None)
    safety = SafetyChecker(http, settings.SOLANA_RPC_URL,
                           settings.BIRDEYE_API_KEY if settings.BIRDEYE_SECURITY else None)
    broker = PaperBroker(state, db, settings)
    live = None
    if settings.WALLET_PRIVATE_KEY and settings.SOLANA_RPC_URL and settings.JUPITER_API_KEY:
        try:
            wallet = SolanaWallet(http, settings.SOLANA_RPC_URL, settings.WALLET_PRIVATE_KEY)
            live = LiveBroker(state, db, settings, http, wallet, settings.JUPITER_API_KEY)
            live.limiter = jupiter.limiter
            logger.info(f"Live broker ready for wallet {wallet.address} (enabled={await state.live_enabled()})")
        except Exception as e:
            logger.error(f"Live broker disabled: could not load wallet ({type(e).__name__})")
    scanner = Scanner(gecko, safety, state, db, settings, notify=tg.send, jupiter=jupiter)
    monitor = Monitor(state, jupiter, broker, settings, notify=tg.send, live_broker=live)
    from src.trading.autopilot import Autopilot
    autopilot = Autopilot(state, db, settings, notify=tg.send) if live else None
    tg.bind(state, db, scanner, monitor, live, autopilot)

    runner = await start_health_server(monitor)
    await tg.start()
    await state.get_balance(settings.PAPER_START_BALANCE_USD)  # initialise paper balance
    if live:
        auto = autopilot and await autopilot.is_auto()
        on = await state.live_enabled()
        live_txt = ("تلقائي — " if auto else "") + ("يعمل" if on else "متوقف")
        n_open = len(await state.get_positions("live"))
        status = f"💰 الحقيقي: <b>{live_txt}</b> · مراكز حقيقية مفتوحة: {n_open}"
    else:
        status = "💰 الحقيقي: غير مُعدّ (لا محفظة) — ورقي فقط"
    await tg.send(f"🔄 <b>أُعيد تشغيل البوت</b> (تحديث أو صيانة)\n{status}\nأرسل /help لقائمة الأوامر.")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass

    async def realistic_opt_once():
        """One-off: re-pick the strategy settings on the realistic back-test (the old ones
        were chosen on wick-inflated results). Applied only if it wins out-of-sample."""
        await asyncio.sleep(120)
        if not db.ready or await state.get_meta("opt_realistic_v1"):
            return
        if tg._guard("optimize"):
            await tg.send("🧪 إعادة اختيار الإعدادات على الاختبار الواقعي (بلا ذيول + انتظار الارتداد)… "
                          "قد يستغرق ذلك بعض الوقت، والتداول مستمر.")
            await tg._optimize_job(auto_apply=True)
            if '"realistic": true' in (await state.get_meta("last_opt") or ""):
                await state.set_meta("opt_realistic_v1", "done")   # only once it really finished

    async def age_analysis_once():
        await asyncio.sleep(240)            # after the start-up checks, off the scan
        if db.ready and not await state.get_meta("age_v2") and tg._guard("regime"):
            if await tg.regime_job(send=True):
                await state.set_meta("age_v2", "done")

    async def reconcile_once():
        await asyncio.sleep(150)
        if db.ready and not await state.get_meta("rec_v1") and tg._guard("reconcile"):
            if await tg.reconcile_job(send=True):
                await state.set_meta("rec_v1", "done")

    async def diagnose_once():
        await asyncio.sleep(240)
        if db.ready and not await state.get_meta("diag_v1"):
            if await tg.diagnose_job():
                await state.set_meta("diag_v1", "done")

    async def cooldown_once():
        await asyncio.sleep(120)
        if db.ready and not await state.get_meta("cool_v1"):
            if await tg.cooldown_job():
                await state.set_meta("cool_v1", "done")

    async def fatcoin_once():
        """Abdullah OK 2026-12-18: delete the fake Fatcoin -100% paper snipe (bad price)."""
        await asyncio.sleep(90)
        if db.ready and not await state.get_meta("fatcoin_del_v1"):
            rows = await db.delete_fake_snipes("Fatcoin")
            logger.info(f"fatcoin cleanup: deleted {rows}")
            await state.set_meta("fatcoin_del_v1", "done")
            await tg.send(f"🧹 حُذفت صفقة القنّاص الوهمية Fatcoin ({len(rows)} سجل). القنّاص الورقي متوقف الآن.")

    async def gate_once():
        await asyncio.sleep(180)
        if db.ready and not await state.get_meta("gate_v1") and tg._guard("whatif"):
            if await tg.whatif_job(""):
                await state.set_meta("gate_v1", "done")

    flow = FlowCollector(db, gecko, jupiter, birdeye, state, settings)
    tg.flow = flow

    async def flow_loop():
        """Research data: pool trades every FLOW_EVERY_MIN, holders every HOLDERS_EVERY_MIN."""
        await asyncio.sleep(120)
        last_holders = 0.0
        while settings.FLOW_COLLECT:
            t0 = time.time()
            try:
                if db.ready:
                    n = new = 0
                    if gecko.paid and not gecko.fallback:
                        n, new = await flow.collect_trades()
                    if time.time() - last_holders >= settings.HOLDERS_EVERY_MIN * 60:
                        h = await flow.collect_holders()
                        last_holders = time.time()
                        logger.info(f"flow: {n} pools, {new} new trades, holders {h} coins, gaps {flow.gaps}")
            except Exception as e:
                logger.warning(f"flow collection failed: {e}")
            every = settings.FLOW_EVERY_MIN if gecko.paid else settings.HOLDERS_EVERY_MIN
            await asyncio.sleep(max(30, every * 60 - (time.time() - t0)))

    async def smart_loop():
        """Once a day: Birdeye top traders of our coins (smart wallets)."""
        await asyncio.sleep(600)
        while True:
            try:
                if db.ready and birdeye.key:
                    await flow.smart_daily()
            except Exception as e:
                logger.warning(f"smart wallets failed: {e}")
            await asyncio.sleep(86400)

    from src.analysis.market import MarketReporter
    market = MarketReporter(db, jupiter, state, settings)
    tg.market = market

    from src.analysis.launches import LaunchTracker
    launches = LaunchTracker(db, jupiter, settings)
    tg.launches = launches

    async def launch_loop():
        await asyncio.sleep(240)
        last_disc = 0.0
        while settings.LAUNCH_TRACK:
            try:
                if db.ready:
                    if time.time() - last_disc >= settings.LAUNCH_EVERY_MIN * 60:
                        n = await launches.discover()
                        last_disc = time.time()
                        if n:
                            logger.info(f"launches: {n} new coins recorded")
                    await launches.track()
            except Exception as e:
                logger.warning(f"launch tracker: {e}")
            await asyncio.sleep(settings.LAUNCH_PRICE_EVERY_MIN * 60)

    from src.analysis.launches import LaunchSniper
    sniper = LaunchSniper(db, jupiter, state, settings, tg.send)
    tg.sniper = sniper

    async def snipe_loop():
        await asyncio.sleep(180)
        last_scan = 0.0
        while settings.SNIPE_PAPER:
            try:
                if db.ready:
                    if time.time() - last_scan >= settings.SNIPE_SCAN_SEC:
                        last_scan = time.time()
                        await sniper.scan()
                    await sniper.manage()
            except Exception as e:
                logger.warning(f"snipe: {e}")
            await asyncio.sleep(settings.SNIPE_POLL_SEC)

    async def market_report_loop():
        """Daily, 5 min after the performance report: top 20 risers + the bot's opportunities."""
        from datetime import datetime, timedelta, timezone
        while True:
            now = datetime.now(timezone.utc)
            nxt = now.replace(hour=settings.DAILY_REPORT_HOUR_UTC, minute=5, second=0, microsecond=0)
            if nxt <= now:
                nxt += timedelta(days=1)
            await asyncio.sleep((nxt - now).total_seconds())
            try:
                if db.ready:
                    movers, opps = await market.run()
                    await tg.send(movers)
                    await tg.send(opps)
                    await tg.send(await launches.report(sniper if settings.SNIPE_PAPER else None))
            except Exception as e:
                logger.exception(f"market report failed: {e}")

    async def variants_once():
        await asyncio.sleep(360)
        if db.ready and not await state.get_meta("variants_v1") and tg._guard("variants"):
            if await tg.variants_job():
                await state.set_meta("variants_v1", "done")

    async def factors_once():
        await asyncio.sleep(300)
        if db.ready and not await state.get_meta("factors_v1") and tg._guard("factors"):
            if await tg.factors_job():
                await state.set_meta("factors_v1", "done")

    async def filters_once():
        await asyncio.sleep(300)
        if db.ready and not await state.get_meta("filters_v1") and tg._guard("factors"):
            if await tg.factors_job(filters=True):
                await state.set_meta("filters_v1", "done")

    async def tp_once():
        await asyncio.sleep(300)
        if db.ready and not await state.get_meta("tpfixed_v1") and tg._guard("variants"):
            if await tg.variants_job(tp=True):
                await state.set_meta("tpfixed_v1", "done")

    async def signals_once():
        # the 2026-12-07 review (scheduled check-in): run once after this deploy
        await asyncio.sleep(240)
        # v2 (12-16): re-run with ~3 weeks of order-flow / smart-wallet / holder data
        if db.ready and not await state.get_meta("signals_v2") and tg._guard("factors"):
            if await tg.signals_job():
                await state.set_meta("signals_v2", "done")

    async def rise_once():
        await asyncio.sleep(300)
        if db.ready and not await state.get_meta("rise_v1"):
            if await tg.rise_job():
                await state.set_meta("rise_v1", "done")

    async def market_once():
        await asyncio.sleep(480)
        if db.ready and not await state.get_meta("market_v1") and tg._guard("market"):
            try:
                movers, opps = await market.run()
                await tg.send(movers)
                await tg.send(opps)
                await state.set_meta("market_v1", "done")
            except Exception as e:
                logger.exception(f"market report failed: {e}")
            finally:
                tg._busy.discard("market")

    async def fine_loop():
        """5-minute candles for the fine back-test: backfill, then top up every hour. The first
        complete backfill sends the 5-minute test once (finetest_v1)."""
        await asyncio.sleep(300)
        while settings.FINE_COLLECT:
            try:
                if gecko.fallback or not gecko.paid:
                    # only on a paid CoinGecko key (demo quota is for candles/shadow/discovery);
                    # a gap of up to ~3.5 days is refilled later (<= 1000 bars per pool)
                    logger.info("fine candles: paused (needs a paid CoinGecko key)")
                    await asyncio.sleep(3600)
                    continue
                await scanner.collect_fine()
                if db.ready and not await state.get_meta("finetest_v1") and tg._guard("finetest"):
                    if await tg.fine_job():
                        await state.set_meta("finetest_v1", "done")
                if db.ready and not await state.get_meta("finegrid_v1") and tg._guard("finegrid"):
                    if await tg.fine_job(grid=True):
                        await state.set_meta("finegrid_v1", "done")
            except Exception as e:
                logger.exception(f"fine collection failed: {e}")
            await asyncio.sleep(settings.FINE_EVERY_MIN * 60)

    async def entry_mode_once():
        await asyncio.sleep(240)
        if db.ready and not await state.get_meta("entrymode_v1") and tg._guard("entrymode"):
            if await tg.entry_mode_job():
                await state.set_meta("entrymode_v1", "done")

    async def check_1127_once():
        """2026-11-27: since the no-rest change (deploy 2026-11-24 19:24 UTC), does paper take the
        back-test's trades? Reconcile + missed opportunities since then."""
        from datetime import datetime, timezone
        await asyncio.sleep(200)
        if db.ready and not await state.get_meta("check1127") and tg._guard("reconcile"):
            await tg.reconcile_job(send=True)
            await tg.missed_job(send=True, since_dt=datetime(2026, 11, 24, 19, 24, tzinfo=timezone.utc))
            await state.set_meta("check1127", "done")

    async def review_1130_once():
        """2026-11-30 review: since the paper-only + no-lower-lows deploy (2026-11-27 11:22 UTC):
        reconcile, missed opportunities, and the 5-minute test on the refreshed data."""
        from datetime import datetime, timezone
        await asyncio.sleep(420)
        if db.ready and not await state.get_meta("review1130") and tg._guard("reconcile"):
            await tg.reconcile_job(send=True)
            await tg.missed_job(send=True, since_dt=datetime(2026, 11, 27, 11, 22, tzinfo=timezone.utc))
            if tg._guard("finetest"):
                await tg.fine_job()
            await state.set_meta("review1130", "done")

    async def paper_only_once():
        """2026-11-27, Abdullah: paper only for 3 days after dropping the lower-lows gate, then he
        decides on live. Autopilot off (so it cannot start live by itself) and live off."""
        await asyncio.sleep(30)
        if await state.get_meta("paper_only_1127"):
            return
        if autopilot:
            await autopilot.disable()
        await state.set_live_enabled(False)
        logger.info("paper-only mode: autopilot disabled, live off (until Abdullah re-enables)")
        await tg.send("🧪 <b>وضع ورقي فقط</b> لمدة 3 أيام (حتى 30/11): أُلغي فلتر القيعان المتناقصة، "
                      "والطيار الآلي والتداول الحقيقي متوقفان. نراجع النتائج ثم تقرر أنت متى نعود للحقيقي.")
        await state.set_meta("paper_only_1127", "done")

    async def launchtest_once():
        await asyncio.sleep(150)
        if db.ready and not await state.get_meta("launchtest_v1"):
            if await tg.launch_test_job():
                await state.set_meta("launchtest_v1", "done")

    async def replay_once():
        await asyncio.sleep(180)
        if db.ready and not await state.get_meta("replay_v2"):
            if await tg.missed_replay_job():
                await state.set_meta("replay_v2", "done")

    async def live_auto_once():
        """2026-12-07: Abdullah approved real trading again (with the 48 h crash filter). Same as
        /live auto: the autopilot starts live when health and the last paper trades are positive and
        stops it by its rules; kill switch 15 $ from the live peak counts from now."""
        await asyncio.sleep(60)
        if not autopilot or await state.get_meta("live_auto_1207"):
            return
        await autopilot.enable()
        status = await autopilot.evaluate()
        logger.info(f"live auto 12-07: {status}")
        await tg.send("🤖 <b>عاد التداول الحقيقي بقرارك (الوضع التلقائي)</b>\n"
                      f"صفقة {settings.LIVE_POSITION_USD:.0f}$ · حتى {settings.LIVE_MAX_OPEN_POSITIONS} مراكز · "
                      f"حد خسارة يومي {settings.LIVE_DAILY_LOSS_USD:.0f}$ · إيقاف طوارئ عند خسارة "
                      f"{settings.AUTO_KILL_USD:.0f}$ من أعلى نقطة · فلتر جديد: لا شراء لعملة هبطت أكثر من "
                      f"{settings.MAX_DROP_48H:.0%} خلال 48 ساعة.\nالحالة: {status}\nللإيقاف: /live off · للطوارئ: /stop")
        await state.set_meta("live_auto_1207", "done")

    async def missed_once():
        await asyncio.sleep(150)
        if db.ready and not await state.get_meta("missed_v2"):
            if await tg.missed_job():
                await state.set_meta("missed_v2", "done")

    async def clear_loss_bans_once():
        """2026-11-24: rests/bans after losses switched off (REST_AFTER_LOSS=False). Lift the ones
        still running (mihao's week, strike bans, 12 h rests); liquidity-collapse bans stay."""
        await asyncio.sleep(20)
        if not db.ready or settings.REST_AFTER_LOSS or await state.get_meta("unban_v1"):
            return
        lifted = []
        for row in await db.closed_positions(since_hours=24 * 8):
            reason = row.get("exit_reason") or ""
            if reason in ("وقف خسارة", "وقف زمني") and await state.r.exists(f"fb:cooldown:{row['mint']}"):
                liq_ban = any(r.get("mint") == row["mint"] and r.get("exit_reason") == "سحب سيولة"
                              for r in await db.closed_positions(since_hours=72))
                if not liq_ban:
                    await state.r.delete(f"fb:cooldown:{row['mint']}")
                    lifted.append(row.get("symbol") or row["mint"][:6])
        lifted = sorted(set(lifted))
        logger.info(f"loss bans lifted: {lifted}")
        await state.set_meta("unban_v1", "done")

    async def selection_once():
        await asyncio.sleep(180)
        if db.ready and not await state.get_meta("sel_v2"):
            if await tg.selection_job():
                await state.set_meta("sel_v2", "done")

    async def exit_once():
        await asyncio.sleep(200)
        if db.ready and not await state.get_meta("exit_v1"):
            if await tg.exit_job():
                await state.set_meta("exit_v1", "done")

    async def health_once():
        await asyncio.sleep(45)
        await scanner.update_health()

    async def price_recorder():
        """Every minute: Jupiter price (what we actually trade at) for watched/held coins and
        the 100 most liquid coins with candle history, to compare with the pool candles."""
        await asyncio.sleep(30)
        universe, refreshed = [], 0.0
        while True:
            try:
                if time.time() - refreshed > 3600 and db.ready:
                    pools = sorted(await db.tracked_pools(min_candles=300),
                                   key=lambda p: -(p.get("liquidity_usd") or 0))
                    universe = list(dict.fromkeys(p["mint"] for p in pools))[:100]
                    refreshed = time.time()
                watch = list((await state.get_watchlist()).keys())
                held = list(await state.held_mints())
                mints = list(dict.fromkeys(held + watch + universe))
                if mints and db.ready:
                    px = await jupiter.prices(mints)
                    await db.save_jup_prices(int(time.time()) // 60 * 60,
                                             {m: v["price"] for m, v in px.items() if v.get("price")})
            except Exception as e:
                logger.warning(f"price recorder: {e}")
            await asyncio.sleep(60 - time.time() % 60)

    async def shadow_loop():
        """Hourly: refresh watched coins' candles and the back-test's verdict/levels."""
        await asyncio.sleep(90)
        while True:
            try:
                await scanner.shadow_refresh()
                if settings.ENTRY_ON_CLOSE:
                    bought = await monitor.enter_signals()
                    if bought:
                        logger.info(f"close-entry signals bought: {bought}")
            except Exception as e:
                logger.exception(f"shadow refresh failed: {e}")
            if settings.ENTRY_ON_CLOSE:
                # next run a few minutes after the next hourly close (the candle is final by then)
                now = time.time()
                nxt = (now // 3600) * 3600 + settings.ENTRY_CLOSE_DELAY_MIN * 60
                if nxt <= now + 60:
                    nxt += 3600
                await asyncio.sleep(max(30, nxt - now))
            else:
                await asyncio.sleep(settings.SHADOW_EVERY_MIN * 60)

    async def autopilot_loop():
        await asyncio.sleep(60)
        while autopilot:
            try:
                await autopilot.evaluate()
            except Exception as e:
                logger.exception(f"autopilot failed: {e}")
            await asyncio.sleep(600)

    tasks = [
        asyncio.create_task(health_once(), name="health-once"),
        asyncio.create_task(exit_once(), name="exit-once"),
        asyncio.create_task(selection_once(), name="selection-once"),
        asyncio.create_task(clear_loss_bans_once(), name="unban-once"),
        asyncio.create_task(diagnose_once(), name="diagnose-once"),
        asyncio.create_task(missed_once(), name="missed-once"),
        asyncio.create_task(cooldown_once(), name="cooldown-once"),
        asyncio.create_task(fatcoin_once(), name="fatcoin-once"),
        asyncio.create_task(gate_once(), name="gate-once"),
        asyncio.create_task(check_1127_once(), name="check-1127"),
        asyncio.create_task(paper_only_once(), name="paper-only-1127"),
        asyncio.create_task(live_auto_once(), name="live-auto-1207"),
        asyncio.create_task(replay_once(), name="replay-1210"),
        asyncio.create_task(launchtest_once(), name="launchtest-1215"),
        asyncio.create_task(review_1130_once(), name="review-1130"),
        asyncio.create_task(entry_mode_once(), name="entry-mode-once"),
        asyncio.create_task(fine_loop(), name="fine-candles"),
        asyncio.create_task(flow_loop(), name="flow"),
        asyncio.create_task(market_report_loop(), name="market-report"),
        asyncio.create_task(launch_loop(), name="launches"),
        asyncio.create_task(snipe_loop(), name="snipe"),
        asyncio.create_task(variants_once(), name="variants-once"),
        asyncio.create_task(rise_once(), name="rise-once"),
        asyncio.create_task(signals_once(), name="signals-once"),
        asyncio.create_task(tp_once(), name="tp-once"),
        asyncio.create_task(factors_once(), name="factors-once"),
        asyncio.create_task(filters_once(), name="filters-once"),
        asyncio.create_task(market_once(), name="market-once"),
        asyncio.create_task(smart_loop(), name="smart-wallets"),
        asyncio.create_task(reconcile_once(), name="reconcile-once"),
        asyncio.create_task(autopilot_loop(), name="autopilot"),
        asyncio.create_task(price_recorder(), name="price-recorder"),
        asyncio.create_task(shadow_loop(), name="shadow"),
        asyncio.create_task(age_analysis_once(), name="age-analysis-once"),
        asyncio.create_task(realistic_opt_once(), name="realistic-opt-once"),
        asyncio.create_task(scanner_loop(scanner, state), name="scanner"),
        asyncio.create_task(monitor.run(), name="monitor"),
        asyncio.create_task(daily_report_loop(db, state, tg.send, equity=monitor.live_equity if live else None), name="daily-report"),
    ]
    await stop.wait()
    logger.info("Shutting down…")
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await tg.stop()
    await runner.cleanup()
    await http.close()
    await db.close()


if __name__ == "__main__":
    asyncio.run(main())
