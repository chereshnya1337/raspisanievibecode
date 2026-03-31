import asyncio
import logging
import aiohttp
from datetime import datetime, timedelta
from aiohttp import ClientSession, ClientError
from bs4 import BeautifulSoup
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, ReplyKeyboardMarkup, KeyboardButton
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# ── Настройки ────────────────────────────────────────────────────────────────
TOKEN = "fatherbot"
TARGET_CHAT_ID = "ВАШ_CHAT_ID"
SITE_URL = "https://rgkript.ru/raspisanie-zanyatiy/"

# Во сколько проверять замены (каждый день в это время)
CHANGES_CHECK_HOUR = 15
CHANGES_CHECK_MINUTE = 0
# ─────────────────────────────────────────────────────────────────────────────

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger(__name__)

bot = Bot(token=TOKEN)
dp = Dispatcher()

# URL последних отправленных замен — чтобы не слать одно и то же дважды
_last_sent_changes_url: str | None = None


# ── Клавиатура ────────────────────────────────────────────────────────────────

def main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📅 Расписание", callback_data="schedule"),
            InlineKeyboardButton(text="🔄 Замены на завтра", callback_data="changes"),
        ]
    ])


def reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📅 Расписание"), KeyboardButton(text="🔄 Замены на завтра")],
        ],
        resize_keyboard=True,
        persistent=True,
    )


# ── Утилиты ───────────────────────────────────────────────────────────────────

async def fetch_file(url: str) -> bytes | None:
    """Скачивает файл по URL, возвращает байты или None при ошибке."""
    try:
        async with ClientSession() as s:
            async with s.get(url, timeout=aiohttp.ClientTimeout(total=30)) as r:
                r.raise_for_status()
                return await r.read()
    except ClientError as e:
        log.error(f"Ошибка скачивания {url}: {e}")
    return None


async def send_file(chat_id: int | str, url: str, caption: str):
    """Скачивает файл и отправляет его в чат."""
    data = await fetch_file(url)
    if data is None:
        await bot.send_message(chat_id, "❌ Ошибка при скачивании файла.")
        return
    filename = url.split("/")[-1].split("?")[0] or "file"
    await bot.send_document(chat_id, types.BufferedInputFile(data, filename), caption=caption)


# ── Расписание ────────────────────────────────────────────────────────────────

async def get_schedule_url() -> str | None:
    """Парсит сайт и возвращает ссылку на XLS-файл расписания."""
    try:
        async with ClientSession() as s:
            async with s.get(SITE_URL, timeout=aiohttp.ClientTimeout(total=15)) as r:
                r.raise_for_status()
                soup = BeautifulSoup(await r.text(), "html.parser")
                for a in soup.find_all("a", href=True):
                    if ".xls" in a["href"]:
                        return a["href"]
    except ClientError as e:
        log.error(f"Ошибка парсинга сайта: {e}")
    return None


async def send_schedule(chat_id: int | str, caption: str = "📅 Актуальное расписание:"):
    url = await get_schedule_url()
    if not url:
        await bot.send_message(chat_id, "❌ Не удалось найти файл расписания на сайте.")
        return
    await send_file(chat_id, url, caption)


# ── Замены ────────────────────────────────────────────────────────────────────

def build_changes_url(date: datetime) -> str:
    """Формирует URL файла замен по шаблону для указанной даты."""
    return (
        f"https://rgkript.ru/wp-content/uploads/"
        f"{date.strftime('%Y/%m')}/ZAMENY-{date.strftime('%d.%m.%Y')}-g.pdf"
    )


async def get_changes_url(date: datetime) -> str | None:
    """
    Сначала ищет ссылку на PDF-замены на сайте.
    Если не нашёл — пробует URL по шаблону через HEAD-запрос.
    """
    # 1. Пробуем найти на сайте
    try:
        async with ClientSession() as s:
            async with s.get(SITE_URL, timeout=aiohttp.ClientTimeout(total=15)) as r:
                r.raise_for_status()
                soup = BeautifulSoup(await r.text(), "html.parser")
                date_str = date.strftime("%d.%m.%Y")
                for a in soup.find_all("a", href=True):
                    href = a["href"]
                    if "ZAMENY" in href.upper() and date_str in href:
                        log.info(f"Замены найдены на сайте: {href}")
                        return href
    except ClientError as e:
        log.error(f"Ошибка парсинга замен: {e}")

    # 2. Пробуем шаблонный URL
    url = build_changes_url(date)
    log.info(f"Замены на сайте не найдены, проверяем напрямую: {url}")
    try:
        async with ClientSession() as s:
            async with s.head(url, timeout=aiohttp.ClientTimeout(total=10)) as r:
                if r.status == 200:
                    return url
    except ClientError:
        pass

    return None


async def check_and_send_changes():
    """Проверяет наличие замен на завтра и отправляет, если ещё не отправляли."""
    global _last_sent_changes_url

    tomorrow = datetime.now() + timedelta(days=1)
    url = await get_changes_url(tomorrow)

    if not url:
        log.info(f"Замены на {tomorrow.strftime('%d.%m.%Y')} не найдены.")
        await bot.send_message(TARGET_CHAT_ID, f"📭 Замен на {tomorrow.strftime('%d.%m.%Y')} нет.")
        return

    if url == _last_sent_changes_url:
        log.info("Замены уже отправлялись, пропускаем.")
        return

    log.info(f"Отправляем замены: {url}")
    await send_file(TARGET_CHAT_ID, url, f"🔄 Замены на {tomorrow.strftime('%d.%m.%Y')}:")
    _last_sent_changes_url = url


# ── Команды ───────────────────────────────────────────────────────────────────

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    await message.answer(
        "👋 Привет! Я бот с расписанием.\n\n"
        "🗓 Расписание — каждую субботу в 15:00 МСК\n"
        "🔄 Замены — каждый день в 15:00 МСК\n\n"
        "Используй кнопки внизу или команды:",
        reply_markup=reply_keyboard(),
    )


@dp.message(Command("schedule"))
async def cmd_schedule(message: types.Message):
    notice = await message.answer("⏳ Скачиваю расписание...")
    await send_schedule(message.chat.id)
    await notice.delete()


@dp.message(Command("changes"))
async def cmd_changes(message: types.Message):
    notice = await message.answer("⏳ Ищу замены на завтра...")
    tomorrow = datetime.now() + timedelta(days=1)
    url = await get_changes_url(tomorrow)
    if url:
        await send_file(message.chat.id, url, f"🔄 Замены на {tomorrow.strftime('%d.%m.%Y')}:")
    else:
        await message.answer(f"📭 Замен на {tomorrow.strftime('%d.%m.%Y')} нет.")
    await notice.delete()


@dp.message(F.text == "📅 Расписание")
async def btn_schedule(message: types.Message):
    notice = await message.answer("⏳ Скачиваю расписание...")
    await send_schedule(message.chat.id)
    await notice.delete()


@dp.message(F.text == "🔄 Замены на завтра")
async def btn_changes(message: types.Message):
    notice = await message.answer("⏳ Ищу замены на завтра...")
    tomorrow = datetime.now() + timedelta(days=1)
    url = await get_changes_url(tomorrow)
    if url:
        await send_file(message.chat.id, url, f"🔄 Замены на {tomorrow.strftime('%d.%m.%Y')}:")
    else:
        await message.answer(f"📭 Замен на {tomorrow.strftime('%d.%m.%Y')} нет.")
    await notice.delete()


# ── Обработчики кнопок ────────────────────────────────────────────────────────

@dp.callback_query(F.data == "schedule")
async def cb_schedule(callback: CallbackQuery):
    await callback.answer("⏳ Скачиваю расписание...")
    await send_schedule(callback.message.chat.id)


@dp.callback_query(F.data == "changes")
async def cb_changes(callback: CallbackQuery):
    await callback.answer("⏳ Ищу замены...")
    tomorrow = datetime.now() + timedelta(days=1)
    url = await get_changes_url(tomorrow)
    if url:
        await send_file(callback.message.chat.id, url, f"🔄 Замены на {tomorrow.strftime('%d.%m.%Y')}:")
    else:
        await callback.message.answer(f"📭 Замен на {tomorrow.strftime('%d.%m.%Y')} нет.")


# ── Запуск ────────────────────────────────────────────────────────────────────

async def main():
    scheduler = AsyncIOScheduler(timezone="Europe/Moscow")

    # Расписание — каждую субботу в 15:00
    scheduler.add_job(
        send_schedule,
        trigger="cron",
        day_of_week="sat",
        hour=15,
        minute=0,
        kwargs={"chat_id": TARGET_CHAT_ID, "caption": "📅 Свежее расписание подъехало!"},
    )

    # Замены — каждый день в заданное время
    scheduler.add_job(
        check_and_send_changes,
        trigger="cron",
        hour=CHANGES_CHECK_HOUR,
        minute=CHANGES_CHECK_MINUTE,
    )

    scheduler.start()
    log.info(
        f"Планировщик запущен.\n"
        f"  📅 Расписание — каждую субботу в 15:00 МСК\n"
        f"  🔄 Замены     — каждый день в {CHANGES_CHECK_HOUR}:{CHANGES_CHECK_MINUTE:02d} МСК"
    )
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())