import asyncio
import logging
import os
from collections import defaultdict, deque
from time import monotonic

from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.utils.chat_action import ChatActionSender
from aiohttp import web
from openai import AsyncOpenAI

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("debt-bot")

# ---------- Настройки ----------
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
API_KEY = os.getenv("PROXYAPI_TOKEN") or os.getenv("OPENAI_API_KEY")
BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.proxyapi.ru/openai/v1")
MODEL = os.getenv("MODEL", "gpt-4o-mini")

if not TELEGRAM_TOKEN:
    raise ValueError("Не найден TELEGRAM_TOKEN в переменных окружения!")
if not API_KEY:
    raise ValueError("Не найден PROXYAPI_TOKEN (или OPENAI_API_KEY) в переменных окружения!")

MAX_INPUT_CHARS = 1500      # максимум символов в одном вопросе
COOLDOWN_SECONDS = 3        # пауза между вопросами одного пользователя
HISTORY_MESSAGES = 10       # сколько последних реплик помнить (вопросы + ответы)
TG_LIMIT = 4000             # лимит Telegram 4096, берём с запасом

SYSTEM_PROMPT = (
    "Ты — дружелюбный финансовый помощник. Помогаешь людям справляться с долгами, "
    "планировать бюджет и экономить. Отвечай на языке пользователя, по делу и без "
    "лишней воды: коротко, с конкретными шагами. Если не хватает данных (доход, "
    "обязательные расходы, размер долга, ставка) — задай уточняющий вопрос. "
    "Не рекомендуй конкретные акции, криптовалюты и рискованные схемы, не обещай "
    "доходность. В вопросах банкротства, судов и коллекторов советуй при необходимости "
    "обратиться к юристу или в банк. Ты не заменяешь профессионального финансового консультанта."
)

client = AsyncOpenAI(api_key=API_KEY, base_url=BASE_URL, timeout=45, max_retries=2)
bot = Bot(token=TELEGRAM_TOKEN)
dp = Dispatcher()

history: dict[int, deque] = defaultdict(lambda: deque(maxlen=HISTORY_MESSAGES))
last_request: dict[int, float] = {}


def split_text(text: str, limit: int = TG_LIMIT) -> list[str]:
    """Режет длинный ответ на части под лимит Telegram."""
    parts = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    if text:
        parts.append(text)
    return parts


# ---------- Команды ----------
@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    await message.answer(
        "Привет! Я финансовый помощник. Помогу разобраться с бюджетом, долгами и экономией.\n\n"
        "Напиши свой вопрос — например, доход, обязательные расходы и сумму долга, "
        "и я предложу план.\n\n"
        "/clear — начать разговор заново\n"
        "/help — подсказка"
    )


@dp.message(Command("help"))
async def cmd_help(message: types.Message):
    await message.answer(
        "Чем подробнее опишешь ситуацию (доход, расходы, долги, ставки), тем точнее будет совет.\n"
        "Я не заменяю профессионального консультанта или юриста.\n\n"
        "/clear — очистить память диалога"
    )


@dp.message(Command("clear"))
async def cmd_clear(message: types.Message):
    history.pop(message.from_user.id, None)
    await message.answer("Готово, начинаем с чистого листа.")


# ---------- Текстовые сообщения ----------
@dp.message(F.text)
async def handle_text(message: types.Message):
    user_id = message.from_user.id
    now = monotonic()

    prev = last_request.get(user_id)
    if prev is not None and now - prev < COOLDOWN_SECONDS:
        await message.answer("Подождите пару секунд перед следующим вопросом 🙂")
        return
    last_request[user_id] = now

    text = message.text.strip()
    if len(text) > MAX_INPUT_CHARS:
        await message.answer(f"Слишком длинное сообщение. Уместитесь, пожалуйста, в {MAX_INPUT_CHARS} символов.")
        return

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        *history[user_id],
        {"role": "user", "content": text},
    ]

    try:
        async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
            response = await client.chat.completions.create(
                model=MODEL,
                messages=messages,
                max_tokens=700,
                temperature=0.5,
            )
        answer = (response.choices[0].message.content or "").strip()
        if not answer:
            raise ValueError("Пустой ответ от модели")
    except Exception:
        log.exception("Ошибка при обращении к ИИ (user_id=%s)", user_id)
        await message.answer("Извините, произошла ошибка. Попробуйте ещё раз чуть позже.")
        return

    history[user_id].extend(
        [
            {"role": "user", "content": text},
            {"role": "assistant", "content": answer},
        ]
    )

    for part in split_text(answer):
        await message.answer(part)


# ---------- Всё остальное (фото, стикеры, голосовые) ----------
@dp.message()
async def handle_other(message: types.Message):
    await message.answer("Пока я понимаю только текстовые сообщения. Напиши вопрос словами 🙂")


# ---------- Мини-сервер для хостинга (health check) ----------
async def health(request: web.Request) -> web.Response:
    return web.Response(text="Debt Bot is running and active!")


async def start_web_server() -> web.AppRunner:
    app = web.Application()
    app.router.add_get("/", health)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", "10000"))
    await web.TCPSite(runner, "0.0.0.0", port).start()
    log.info("Веб-сервер запущен на порту %s", port)
    return runner


async def main():
    runner = await start_web_server()
    try:
        # на случай, если раньше был включён webhook — иначе polling не заработает
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        log.info("Бот остановлен.")
