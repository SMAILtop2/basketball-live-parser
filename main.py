import asyncio
import os
import time
import re
from loguru import logger
from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from dotenv import load_dotenv
from playwright.async_api import async_playwright

# --- CONFIG ---
load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
CHANNEL_ID = os.getenv("CHANNEL_ID")

# URLs
FLASHSCORE_URL = "https://www.flashscorekz.com/basketball/"
# Прямая ссылка на LIVE раздел немецкой версии Sofascore
SOFASCORE_URL = "https://www.sofascore.com/de/basketball/live"

# Хранилище (set для быстрого поиска)
processed_matches = set()
processed_pre_warnings = set()
processed_hashes = set()  # Для дедупликации между сайтами

# Таймеры
LAST_CLEANUP_TIME = time.time()
CLEANUP_INTERVAL = 3600 * 3  # Раз в 3 часа чистим память

bot = Bot(token=BOT_TOKEN)


class BasketballOTParser:
    def __init__(self):
        self.browser = None
        self.context = None
        self.page_fs = None  # Flashscore
        self.page_sc = None  # Sofascore

    async def start_browser(self, p):
        """Запуск браузера и открытие двух вкладок"""
        logger.info("🚀 Запускаем браузер...")
        self.browser = await p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled"]
        )
        self.context = await self.browser.new_context(
            viewport={'width': 1920, 'height': 1080},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        )

        # Вкладка 1: Flashscore
        self.page_fs = await self.context.new_page()
        # Вкладка 2: Sofascore
        self.page_sc = await self.context.new_page()

        # Инициализация сайтов
        await self.load_flashscore()
        await self.load_sofascore()

    async def load_flashscore(self):
        """Загрузка Flashscore"""
        try:
            logger.info("🌍 Flashscore: Загрузка...")
            await self.page_fs.goto(FLASHSCORE_URL, wait_until="domcontentloaded", timeout=60000)
            await asyncio.sleep(2)
            try:
                live_tab = self.page_fs.locator(".filters__tab").filter(has_text="LIVE")
                if await live_tab.count() > 0:
                    await live_tab.click()
                    logger.info("✅ Flashscore: LIVE активен")
                    await asyncio.sleep(2)
            except:
                pass
            await self.scroll_page(self.page_fs)
        except Exception as e:
            logger.error(f"❌ Flashscore init error: {e}")

    async def load_sofascore(self):
        """Загрузка Sofascore (Оригинал / DE / Live Direct)"""
        try:
            logger.info("🌍 Sofascore: Загрузка (Live Direct)...")
            await self.page_sc.goto(SOFASCORE_URL, wait_until="domcontentloaded", timeout=60000)
            await asyncio.sleep(5)

            # Попытка принять куки (на всякий случай, чтобы не мешали)
            try:
                cookie_btn = self.page_sc.locator('button').filter(
                    has_text=re.compile(r"Einverstanden|Agree|Accept|Akzeptieren", re.IGNORECASE))

                if await cookie_btn.count() > 0:
                    await cookie_btn.first.click(force=True, timeout=2000)
                    logger.info("🍪 Sofascore: Куки приняты")
            except:
                pass

            logger.info("✅ Sofascore: Загружен (раздел Live)")
            await self.scroll_page(self.page_sc)

        except Exception as e:
            logger.error(f"❌ Sofascore init error: {e}")

    async def scroll_page(self, page):
        """Прокрутка страницы"""
        try:
            for _ in range(3):
                await page.mouse.wheel(0, 15000)
                await asyncio.sleep(0.5)
        except:
            pass

    def get_match_hash(self, home, away):
        """Создает уникальный ключ для дедупликации команд с разных сайтов"""
        h = re.sub(r'[^a-zA-Zа-яА-Я0-9]', '', home.lower())
        a = re.sub(r'[^a-zA-Zа-яА-Я0-9]', '', away.lower())
        return "".join(sorted([h, a]))

    # ==========================
    # ПАРСИНГ FLASHSCORE
    # ==========================
    async def parse_flashscore(self):
        matches = []
        warnings = []

        try:
            if self.page_fs.is_closed(): return [], []
            all_rows = await self.page_fs.locator(".wcl-leagueHeader, .headerLeague, .event__match").all()

            if len(all_rows) == 0:
                await self.page_fs.reload(wait_until="domcontentloaded")
                return [], []

            current_league = "Турнир не определен"

            for row in all_rows:
                try:
                    class_attr = await row.get_attribute("class")
                    if not class_attr: continue

                    if "headerLeague" in class_attr or "leagueHeader" in class_attr:
                        text = await row.inner_text()
                        cleaned = text.replace("\n", ": ").strip()
                        if len(cleaned) > 3: current_league = cleaned
                        continue

                    elif "event__match" in class_attr:
                        match_id = (await row.get_attribute("id")).split('_')[-1]

                        stage_el = row.locator(".event__stage--block")
                        if await stage_el.count() == 0: continue
                        stage_text = (await stage_el.inner_text()).strip().upper()

                        home_score_el = row.locator(".event__score--home")
                        away_score_el = row.locator(".event__score--away")
                        if await home_score_el.count() == 0: continue

                        h_s = await home_score_el.inner_text()
                        a_s = await away_score_el.inner_text()
                        if not h_s.isdigit() or not a_s.isdigit(): continue

                        score_h_int = int(h_s)
                        score_a_int = int(a_s)

                        home = await row.locator(".event__participant--home").inner_text()
                        away = await row.locator(".event__participant--away").inner_text()

                        match_hash = self.get_match_hash(home, away)

                        data = {
                            "id": match_id, "home": home, "away": away,
                            "score": f"{h_s}:{a_s}", "status": stage_text,
                            "url": f"https://www.flashscorekz.com/match/{match_id}/#match-summary",
                            "league": current_league, "source": "Flashscore",
                            "hash": match_hash
                        }

                        # --- ЛОГИКА WARNING (NCAA + 4Q) ---

                        # 1. Проверяем, конец ли это основного времени
                        # Для NCAA это "2-я половина" (2nd Half), для остальных "4-я четверть"
                        is_4th = "4-Я" in stage_text or "4TH" in stage_text or "Q4" in stage_text
                        is_2nd_half = "2-Я ПОЛОВИНА" in stage_text or "2ND" in stage_text or "H2" in stage_text  # Для NCAA

                        is_ending_period = is_4th or is_2nd_half

                        # 2. Проверяем время (концовка)
                        # Ищем 10, 12 (NBA), 20 (NCAA) или таймер 00:XX
                        # В регулярке Flashscore статус часто просто "4-я четверть", а время в отдельном span, но в inner_text строки оно есть
                        is_timer_ending = False
                        if bool(re.search(r'\b10\b', stage_text)) or "10'" in stage_text: is_timer_ending = True  # Euro
                        if bool(re.search(r'\b12\b', stage_text)) or "12'" in stage_text: is_timer_ending = True  # NBA
                        if bool(re.search(r'\b20\b', stage_text)) or "20'" in stage_text: is_timer_ending = True  # NCAA
                        if "00:" in stage_text: is_timer_ending = True  # Последняя минута

                        # 3. Особый кейс: Статус "Завершен" (Finished), но счет равный
                        # Flashscore часто ставит "Завершен" перед тем, как переключить на OT
                        is_finished_tied = (
                                                       "ЗАВЕРШЕН" in stage_text or "КОНЕЦ" in stage_text or "FINISHED" in stage_text) and (
                                                       score_h_int == score_a_int)

                        # УСЛОВИЕ WARNING:
                        # (Конец периода И время вышло И ничья) ИЛИ (Статус "Завершен" И ничья)
                        if (
                                is_ending_period and is_timer_ending and score_h_int == score_a_int and score_h_int > 0) or (
                                is_finished_tied and score_h_int > 0):
                            warnings.append(data)

                        # --- ЛОГИКА OT ---
                        is_ot = "OT" in stage_text or "ОТ" in stage_text or "ОВЕРТАЙМ" in stage_text
                        # Если статус "Завершен", мы это уже обработали как Warning выше, в OT отправляем только явный OT
                        stop_for_ot = ["ОТМЕНЕН", "ЗАВЕРШЕН", "КОНЕЦ", "FRO", "AOT", "ПОСЛЕ", "AFTER", "FINISHED"]

                        if is_ot and not any(w in stage_text for w in stop_for_ot):
                            matches.append(data)

                except:
                    continue
        except Exception as e:
            logger.error(f"Flashscore parse error: {e}")

        return matches, warnings

    # ==========================
    # ПАРСИНГ SOFASCORE (DE Direct)
    # ==========================
    async def parse_sofascore(self):
        matches = []
        warnings = []

        try:
            if self.page_sc.is_closed(): return [], []

            # Ищем ссылки на матчи
            rows = await self.page_sc.locator('a[href*="/basketball/"]').all()

            if len(rows) < 2:
                return [], []

            for row in rows:
                try:
                    full_text = await row.inner_text()
                    full_text_upper = full_text.upper()

                    if not any(char.isdigit() for char in full_text): continue

                    # === СТАТУС ===
                    # OT
                    is_ot = "VERLÄNGERUNG" in full_text_upper or "OT" in full_text_upper or "N.V." in full_text_upper

                    # 4 Четверть или 2 Половина (NCAA)
                    is_4th = "4. VIERTEL" in full_text_upper or "Q4" in full_text_upper or "V4" in full_text_upper
                    is_2nd_half = "2. HALBZEIT" in full_text_upper or "H2" in full_text_upper  # NCAA

                    # Стоп-слова
                    if "BEENDET" in full_text_upper or "NACH VERL." in full_text_upper or "ENDE" in full_text_upper:
                        continue

                    # === СЧЕТ ===
                    nums = re.findall(r'\d+', full_text)
                    all_nums = [int(n) for n in nums]

                    if len(all_nums) < 2: continue

                    # Берем последние два числа (предполагаем, что это счет)
                    h_s = all_nums[-2]
                    a_s = all_nums[-1]

                    # Хеш
                    clean_text = re.sub(r'\d+|VIERTEL|Q4|OT|VERLÄNGERUNG|N\.V\.|HALBZEIT|-|:', '', full_text_upper)
                    match_hash = self.get_match_hash(clean_text, "")

                    link = await row.get_attribute("href")
                    full_url = "https://www.sofascore.com" + link if link else SOFASCORE_URL

                    data = {
                        "id": match_hash,
                        "home": "Home Team", "away": "Away Team",
                        "score": f"{h_s}:{a_s}",
                        "status": "LIVE (Sofa DE)",
                        "url": full_url,
                        "league": "Sofascore",
                        "source": "Sofascore",
                        "hash": match_hash
                    }

                    # OT
                    if is_ot:
                        matches.append(data)

                    # WARNING
                    # Время: 10:00, 12:00, 20:00 (NCAA) или < 1 мин (00:)
                    is_time_mark = "10:00" in full_text or "12:00" in full_text or "20:00" in full_text or "00:" in full_text or "0:00" in full_text

                    if (is_4th or is_2nd_half) and is_time_mark:
                        if h_s == a_s and h_s > 0:
                            warnings.append(data)

                except:
                    continue
        except Exception as e:
            logger.error(f"Sofascore parse error: {e}")

        return matches, warnings

    async def reload_pages(self):
        """Безопасная перезагрузка страниц"""
        logger.info("🔄 Плановая перезагрузка страниц...")
        try:
            await self.page_fs.reload()
            await self.page_sc.reload()
            await asyncio.sleep(3)
            await self.scroll_page(self.page_fs)
            await self.scroll_page(self.page_sc)
        except:
            pass


async def main():
    parser = BasketballOTParser()
    logger.info("=== Бот запущен (Dual Mode: Flashscore + Sofascore DE Direct) ===")

    async with async_playwright() as p:
        await parser.start_browser(p)
        last_reload_time = time.time()

        while True:
            # 1. Запускаем парсинг
            task_fs = parser.parse_flashscore()
            task_sc = parser.parse_sofascore()

            res_fs, res_sc = await asyncio.gather(task_fs, task_sc)
            matches_fs, warn_fs = res_fs
            matches_sc, warn_sc = res_sc

            # --- ОБЪЕДИНЕНИЕ ---
            all_ot_to_send = []
            all_warn_to_send = []

            # 1. Flashscore
            for m in matches_fs:
                if m['id'] not in processed_matches:
                    all_ot_to_send.append(m)
                    processed_matches.add(m['id'])
                    processed_hashes.add(m['hash'])

            for m in warn_fs:
                if m['id'] not in processed_pre_warnings and m['id'] not in processed_matches:
                    all_warn_to_send.append(m)
                    processed_pre_warnings.add(m['id'])
                    processed_hashes.add(m['hash'])

            # 2. Sofascore
            for m in matches_sc:
                if m['hash'] in processed_hashes: continue
                all_ot_to_send.append(m)
                processed_hashes.add(m['hash'])
                processed_matches.add(m['hash'])

            for m in warn_sc:
                if m['hash'] in processed_hashes: continue
                all_warn_to_send.append(m)
                processed_hashes.add(m['hash'])
                processed_pre_warnings.add(m['hash'])

            # --- РАССЫЛКА ---
            for m in all_warn_to_send:
                source_icon = "⚡️" if m['source'] == "Flashscore" else "🛡"
                text = (
                    f"⚠️ <b>ВОЗМОЖЕН ОВЕРТАЙМ!</b>\n"
                    f"🏆 <b>{m['league']}</b>\n\n"
                    f"🏟 <b>{m['home']} — {m['away']}</b>\n"
                    f"🔢 Счет: <code>{m['score']}</code>\n"
                    f"⏳ Статус: <b>{m['status']}</b>\n"
                    f"📡 Источник: {source_icon} {m['source']}\n"
                    f"<i>(Концовка, ничья)</i>"
                )
                kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="👀 Открыть матч", url=m['url'])]])
                try:
                    await bot.send_message(CHANNEL_ID, text, parse_mode="HTML", reply_markup=kb)
                    logger.success(f"Warning sent ({m['source']})")
                    await asyncio.sleep(1)
                except:
                    pass

            #for m in all_ot_to_send:
            #    source_icon = "⚡️" if m['source'] == "Flashscore" else "🛡"
             #   text = (
             #       f"🏀 <b>OVERTIME DETECTED!</b>\n"
             #       f"🏆 <b>{m['league']}</b>\n\n"
             #       f"🏟 <b>{m['home']} — {m['away']}</b>\n"
             #       f"🔢 Счет: <code>{m['score']}</code>\n"
             #       f"⏳ Статус: <b>{m['status']}</b>\n"
             #       f"📡 Источник: {source_icon} {m['source']}"
             #   )
             #   kb = InlineKeyboardMarkup(
             #       inline_keyboard=[[InlineKeyboardButton(text="⚡️ Открыть матч", url=m['url'])]])
             #   try:
              #      await bot.send_message(CHANNEL_ID, text, parse_mode="HTML", reply_markup=kb)
             #       logger.success(f"OT sent ({m['source']})")
             #       await asyncio.sleep(1)
             #   except:
              #      pass

            await asyncio.sleep(10)

            if time.time() - last_reload_time > 1800:
                await parser.reload_pages()
                last_reload_time = time.time()

            global LAST_CLEANUP_TIME
            if time.time() - LAST_CLEANUP_TIME > CLEANUP_INTERVAL:
                processed_matches.clear()
                processed_pre_warnings.clear()
                processed_hashes.clear()
                LAST_CLEANUP_TIME = time.time()
                logger.info("🧹 Кеш матчей очищен")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Бот остановлен")