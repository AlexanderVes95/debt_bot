import asyncio
import html
import logging
import os
from collections import defaultdict, deque
from time import monotonic
from urllib.parse import quote

from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command, CommandObject, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)
from aiogram.utils.chat_action import ChatActionSender
from aiohttp import web
from openai import AsyncOpenAI

from debt_calc import build_report, fmt_money, parse_number
from storage import create_storage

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
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or 0)

if not TELEGRAM_TOKEN:
    raise ValueError("Не найден TELEGRAM_TOKEN в переменных окружения!")
if not API_KEY:
    raise ValueError("Не найден PROXYAPI_TOKEN (или OPENAI_API_KEY) в переменных окружения!")

AI_DAILY_LIMIT = int(os.getenv("AI_DAILY_LIMIT", "15"))  # ИИ-вопросов в день на человека
REF_BONUS = 5               # +вопросов в день за каждого приглашённого друга
REF_BONUS_MAX_FRIENDS = 10  # бонус считается максимум за 10 друзей
MAX_DEBTS = 10
MAX_INPUT_CHARS = 1500
COOLDOWN_SECONDS = 3
HISTORY_MESSAGES = 10
TG_LIMIT = 4000

SYSTEM_PROMPT = (
    "Ты — дружелюбный финансовый помощник. Помогаешь людям справляться с долгами, "
    "планировать бюджет и экономить. Отвечай на языке пользователя, по делу и без "
    "лишней воды: коротко, с конкретными шагами. Если не хватает данных (доход, "
    "обязательные расходы, размер долга, ставка) — задай уточняющий вопрос. "
    "Не рекомендуй конкретные акции, криптовалюты и рискованные схемы, не обещай "
    "доходность. В вопросах банкротства, судов и коллекторов советуй при необходимости "
    "обратиться к юристу или в банк. Ты не заменяешь профессионального финансового консультанта."
)

BTN_PLAN = "💳 План выхода из долгов"
BTN_ASK = "🤖 Вопрос ИИ"
BTN_DEBTS = "📋 Мои долги"
BTN_INVITE = "👥 Пригласить друга"
BTN_HELP = "ℹ️ Помощь"

client = AsyncOpenAI(api_key=API_KEY, base_url=BASE_URL, timeout=45, max_retries=2)
bot = Bot(token=TELEGRAM_TOKEN)
dp = Dispatcher()  # FSM-состояния хранятся в памяти
storage = create_storage()

BOT_USERNAME = ""
history: dict[int, deque] = defaultdict(lambda: deque(maxlen=HISTORY_MESSAGES))
last_request: dict[int, float] = {}
last_plan: dict[int, str] = {}


class DebtForm(StatesGroup):
    name = State()
    balance = State()
    rate = State()
    min_payment = State()


class BudgetForm(StatesGroup):
    amount = State()


# ---------- Вспомогательное ----------
def main_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_PLAN)],
            [KeyboardButton(text=BTN_ASK), KeyboardButton(text=BTN_DEBTS)],
            [KeyboardButton(text=BTN_INVITE), KeyboardButton(text=BTN_HELP)],
        ],
        resize_keyboard=True,
    )


def ikb(*rows) -> InlineKeyboardMarkup:
    """rows: списки пар (текст, callback_data)."""
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in rows]
    )


def invite_link(user_id: int) -> str:
    return f"https://t.me/{BOT_USERNAME}?start=ref_{user_id}"


def share_button(user_id: int) -> InlineKeyboardButton:
    text = "Бот считает план выхода из долгов: когда погасишь и сколько сэкономишь на процентах"
    url = f"https://t.me/share/url?url={quote(invite_link(user_id))}&text={quote(text)}"
    return InlineKeyboardButton(text="📤 Отправить другу", url=url)


def split_text(text: str, limit: int = TG_LIMIT) -> list[str]:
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


def format_debts(debts: list[dict]) -> str:
    lines = ["📋 <b>Ваши долги</b>"]
    for n, d in enumerate(debts, 1):
        lines.append(
            f"{n}. {html.escape(d['name'])} — {fmt_money(d['balance'])}, "
            f"{d['rate']:g}% годовых, минимум {fmt_money(d['min_payment'])}"
        )
    total = sum(d["balance"] for d in debts)
    lines.append(f"\nИтого: {fmt_money(total)}")
    return "\n".join(lines)


async def daily_limit(user_id: int) -> int:
    friends = await storage.count_referrals(user_id)
    return AI_DAILY_LIMIT + REF_BONUS * min(friends, REF_BONUS_MAX_FRIENDS)


async def answer_with_ai(message: types.Message, user_id: int, user_text: str, remember: bool = True):
    now = monotonic()
    prev = last_request.get(user_id)
    if prev is not None and now - prev < COOLDOWN_SECONDS:
        await message.answer("Подождите пару секунд перед следующим запросом 🙂")
        return
    last_request[user_id] = now

    limit = await daily_limit(user_id)
    used = await storage.incr_usage(user_id)
    if used > limit:
        await message.answer(
            f"Дневной лимит ИИ-вопросов ({limit}) исчерпан, завтра он обновится.\n"
            f"Хотите больше? За каждого приглашённого друга +{REF_BONUS} вопросов в день.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[share_button(user_id)]]),
        )
        return

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        *(history[user_id] if remember else []),
        {"role": "user", "content": user_text},
    ]
    try:
        async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
            response = await client.chat.completions.create(
                model=MODEL, messages=messages, max_tokens=700, temperature=0.5
            )
        answer = (response.choices[0].message.content or "").strip()
        if not answer:
            raise ValueError("Пустой ответ от модели")
    except Exception:
        log.exception("Ошибка при обращении к ИИ (user_id=%s)", user_id)
        await message.answer("Извините, произошла ошибка. Попробуйте ещё раз чуть позже.")
        return

    if remember:
        history[user_id].extend(
            [{"role": "user", "content": user_text}, {"role": "assistant", "content": answer}]
        )
    for part in split_text(answer):
        await message.answer(part)


# ---------- Команды ----------
WELCOME = (
    "Привет! 👋 Я помогу выйти из долгов и навести порядок в бюджете.\n\n"
    "💳 Посчитаю точный план: когда вы освободитесь от долгов и сколько сэкономите на процентах.\n"
    "🤖 Отвечу на финансовые вопросы.\n\n"
    "Нажмите «💳 План выхода из долгов» — это займёт пару минут."
)

HELP_TEXT = (
    "Что я умею:\n"
    "💳 План выхода из долгов — вы вводите долги, я считаю два способа погашения "
    "(лавина и снежный ком) и показываю даты и переплату.\n"
    "🤖 Вопрос ИИ — просто напишите вопрос обычным сообщением.\n"
    "👥 Пригласить друга — за каждого друга больше ИИ-вопросов в день.\n\n"
    "/cancel — отменить ввод\n"
    "/clear — очистить память диалога с ИИ\n\n"
    "Расчёты ориентировочные. Я не заменяю финансового консультанта или юриста."
)


@dp.message(Command("start"))
async def cmd_start(message: types.Message, command: CommandObject, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    ref = None
    if command.args and command.args.startswith("ref_"):
        try:
            ref = int(command.args[4:])
        except ValueError:
            ref = None
        if ref == uid:
            ref = None

    is_new = await storage.register_user(uid, ref)
    if is_new and ref:
        try:
            await bot.send_message(
                ref, f"🎉 По вашей ссылке пришёл новый пользователь! Ваш лимит ИИ-вопросов вырос на {REF_BONUS} в день."
            )
        except Exception:
            log.info("Не удалось уведомить пригласившего %s", ref)

    await message.answer(WELCOME, reply_markup=main_kb())


@dp.message(Command("help"))
@dp.message(F.text == BTN_HELP)
async def cmd_help(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer(HELP_TEXT, reply_markup=main_kb())


@dp.message(Command("cancel"))
async def cmd_cancel(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("Отменено.", reply_markup=main_kb())


@dp.message(Command("clear"))
async def cmd_clear(message: types.Message):
    history.pop(message.from_user.id, None)
    await message.answer("Память диалога с ИИ очищена.")


@dp.message(Command("stats"))
async def cmd_stats(message: types.Message):
    if not ADMIN_ID or message.from_user.id != ADMIN_ID:
        return
    s = await storage.stats()
    await message.answer(
        f"👥 Всего пользователей: {s['total']}\n"
        f"🆕 Новых сегодня: {s['new_today']}\n"
        f"🔗 Пришло по приглашениям: {s['referred']}\n"
        f"🤖 ИИ-запросов сегодня: {s['ai_today']}"
    )


# ---------- Кнопки меню ----------
@dp.message(F.text == BTN_ASK)
async def btn_ask(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("Просто напишите свой вопрос о деньгах обычным сообщением 👇")


@dp.message(F.text == BTN_INVITE)
async def btn_invite(message: types.Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    friends = await storage.count_referrals(uid)
    await message.answer(
        f"Ваша ссылка для друзей:\n{invite_link(uid)}\n\n"
        f"Приглашено: {friends}. За каждого друга +{REF_BONUS} ИИ-вопросов в день "
        f"(до {REF_BONUS_MAX_FRIENDS} друзей).",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[share_button(uid)]]),
    )


@dp.message(F.text.in_({BTN_PLAN, BTN_DEBTS}))
async def btn_plan(message: types.Message, state: FSMContext):
    await state.clear()
    debts = await storage.get_debts(message.from_user.id)
    if not debts:
        await message.answer("Давайте добавим ваши долги — это займёт минуту.")
        await start_debt_form(message, state)
        return
    await message.answer(
        format_debts(debts),
        parse_mode="HTML",
        reply_markup=ikb(
            [("📊 Рассчитать план", "plan:calc")],
            [("➕ Добавить долг", "plan:add"), ("🗑 Очистить всё", "plan:clear")],
        ),
    )


# ---------- Ввод долга ----------
async def start_debt_form(message: types.Message, state: FSMContext):
    await state.set_state(DebtForm.name)
    await message.answer(
        "Как назвать долг? Например: Кредитка Сбера\n(отмена — /cancel)"
    )


@dp.callback_query(F.data == "plan:add")
async def cb_add(callback: types.CallbackQuery, state: FSMContext):
    await callback.answer()
    debts = await storage.get_debts(callback.from_user.id)
    if len(debts) >= MAX_DEBTS:
        await callback.message.answer(f"Максимум {MAX_DEBTS} долгов. Удалите старые или очистите список.")
        return
    await start_debt_form(callback.message, state)


@dp.message(DebtForm.name, F.text)
async def debt_name(message: types.Message, state: FSMContext):
    name = message.text.strip()
    if not 1 <= len(name) <= 40:
        await message.answer("Название должно быть от 1 до 40 символов. Попробуйте ещё раз.")
        return
    await state.update_data(name=name)
    await state.set_state(DebtForm.balance)
    await message.answer("Сколько осталось выплатить (остаток долга, ₽)? Например: 150000 или 150к")


@dp.message(DebtForm.balance, F.text)
async def debt_balance(message: types.Message, state: FSMContext):
    value = parse_number(message.text)
    if value is None or value <= 0:
        await message.answer("Не понял сумму. Напишите число, например: 150000 или 150 000")
        return
    await state.update_data(balance=value)
    await state.set_state(DebtForm.rate)
    await message.answer("Годовая процентная ставка, %? Если без процентов — напишите 0.")


@dp.message(DebtForm.rate, F.text)
async def debt_rate(message: types.Message, state: FSMContext):
    value = parse_number(message.text)
    if value is None or not 0 <= value <= 300:
        await message.answer("Не понял ставку. Напишите число от 0 до 300, например: 24.9")
        return
    await state.update_data(rate=value)
    await state.set_state(DebtForm.min_payment)
    await message.answer("Минимальный ежемесячный платёж, ₽? Например: 5000")


@dp.message(DebtForm.min_payment, F.text)
async def debt_min_payment(message: types.Message, state: FSMContext):
    value = parse_number(message.text)
    if value is None or value <= 0:
        await message.answer("Не понял сумму. Напишите число, например: 5000")
        return
    data = await state.get_data()
    await state.clear()
    uid = message.from_user.id
    await storage.add_debt(uid, data["name"], data["balance"], data["rate"], value)
    count = len(await storage.get_debts(uid))
    await message.answer(
        f"✅ Добавлено: {html.escape(data['name'])} — {fmt_money(data['balance'])}, "
        f"{data['rate']:g}%, минимум {fmt_money(value)}.\nВсего долгов: {count}.",
        parse_mode="HTML",
        reply_markup=ikb([("➕ Ещё долг", "plan:add"), ("📊 Рассчитать план", "plan:calc")]),
    )


# ---------- Очистка ----------
@dp.callback_query(F.data == "plan:clear")
async def cb_clear(callback: types.CallbackQuery):
    await callback.answer()
    await callback.message.answer(
        "Удалить все долги?", reply_markup=ikb([("Да, удалить", "plan:clear_yes"), ("Отмена", "plan:cancel")])
    )


@dp.callback_query(F.data == "plan:clear_yes")
async def cb_clear_yes(callback: types.CallbackQuery):
    await callback.answer()
    await storage.clear_debts(callback.from_user.id)
    await callback.message.answer("Список долгов очищен.")


@dp.callback_query(F.data == "plan:cancel")
async def cb_cancel(callback: types.CallbackQuery):
    await callback.answer()
    await callback.message.answer("Отменено.")


# ---------- Бюджет и расчёт ----------
@dp.callback_query(F.data == "plan:calc")
async def cb_calc(callback: types.CallbackQuery, state: FSMContext):
    await callback.answer()
    uid = callback.from_user.id
    debts = await storage.get_debts(uid)
    if not debts:
        await callback.message.answer(
            "Сначала добавьте хотя бы один долг.", reply_markup=ikb([("➕ Добавить долг", "plan:add")])
        )
        return
    total_min = sum(d["min_payment"] for d in debts)
    saved = await storage.get_budget(uid)
    await state.set_state(BudgetForm.amount)
    await callback.message.answer(
        "Сколько всего в месяц вы можете направлять на долги (включая минимальные платежи)?\n"
        f"Минимум по вашим долгам: {fmt_money(total_min)}. Напишите число, например: 30000",
        reply_markup=ikb([(f"Оставить {fmt_money(saved)}", "budget:keep")]) if saved else None,
    )


@dp.callback_query(F.data == "budget:keep")
async def cb_budget_keep(callback: types.CallbackQuery, state: FSMContext):
    await callback.answer()
    await state.clear()
    await run_calc(callback.message, callback.from_user.id)


@dp.message(BudgetForm.amount, F.text)
async def budget_amount(message: types.Message, state: FSMContext):
    value = parse_number(message.text)
    if value is None or value <= 0:
        await message.answer("Не понял сумму. Напишите число, например: 30000")
        return
    await state.clear()
    await storage.set_budget(message.from_user.id, value)
    await run_calc(message, message.from_user.id)


async def run_calc(message: types.Message, user_id: int):
    debts = await storage.get_debts(user_id)
    budget = await storage.get_budget(user_id)
    if not debts or budget is None:
        await message.answer("Не хватает данных. Нажмите «💳 План выхода из долгов».")
        return

    text, summary = build_report(debts, budget)
    if summary:
        last_plan[user_id] = summary
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🤖 Объяснить простыми словами", callback_data="plan:explain")],
                [
                    InlineKeyboardButton(text="✏️ Изменить бюджет", callback_data="plan:calc"),
                    InlineKeyboardButton(text="➕ Долг", callback_data="plan:add"),
                ],
                [share_button(user_id)],
            ]
        )
    else:
        kb = ikb([("✏️ Изменить бюджет", "plan:calc")])
    await message.answer(text, parse_mode="HTML", reply_markup=kb)


@dp.callback_query(F.data == "plan:explain")
async def cb_explain(callback: types.CallbackQuery):
    await callback.answer()
    uid = callback.from_user.id
    summary = last_plan.get(uid)
    if not summary:
        await callback.message.answer("Сначала рассчитайте план.")
        return
    prompt = (
        "Ниже — готовый расчёт плана погашения долгов (цифры уже точные, не пересчитывай их). "
        "Объясни простыми словами, что он означает, и дай 3–5 практичных советов, как ускорить "
        "погашение и не брать новые долги. Без воды.\n\n" + summary
    )
    await answer_with_ai(callback.message, uid, prompt, remember=False)


# ---------- Свободные вопросы ИИ ----------
@dp.message(F.text, StateFilter(None))
async def handle_text(message: types.Message):
    text = message.text.strip()
    if len(text) > MAX_INPUT_CHARS:
        await message.answer(f"Слишком длинное сообщение. Уместитесь, пожалуйста, в {MAX_INPUT_CHARS} символов.")
        return
    await answer_with_ai(message, message.from_user.id, text)


@dp.message()
async def handle_other(message: types.Message):
    await message.answer("Пока я понимаю только текстовые сообщения 🙂")


# ---------- Мини-сервер для хостинга ----------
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
    global BOT_USERNAME
    await storage.init()
    BOT_USERNAME = (await bot.get_me()).username
    runner = await start_web_server()
    try:
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Главное меню"),
                BotCommand(command="help", description="Что умеет бот"),
                BotCommand(command="cancel", description="Отменить ввод"),
                BotCommand(command="clear", description="Очистить память диалога с ИИ"),
            ]
        )
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        await storage.close()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        log.info("Бот остановлен.")
