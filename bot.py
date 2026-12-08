import asyncio
import logging
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.utils.keyboard import ReplyKeyboardBuilder
from openai import AsyncOpenAI

# Настройка логирования
logging.basicConfig(level=logging.INFO)

# 1. ВАШИ ТОКЕНЫ (Введите их прямо тут)
TELEGRAM_TOKEN = "9126709972:AAG4HLXDaOsILjLHTzOkL4Mp1SjC1dUaIPY"
PROXYAPI_KEY = "sk-OwaoM6dzMPG01IaoqHJ1lnaFErLPs3rL"

bot = Bot(token=TELEGRAM_TOKEN)
dp = Dispatcher()

# 2. НАСТРОЙКА ИИ ЧЕРЕЗ PROXYAPI
openai_client = AsyncOpenAI(
    api_key=PROXYAPI_KEY, 
    base_url="https://api.proxyapi.ru/openai/v1"
)

SYSTEM_PROMPT = (
    "Ты — профессиональный финансовый консультант по борьбе с долгами и микрозаймами. "
    "Помогай людям выходить из долговой ямы, составлять планы погашения (снежный ком/лавина), "
    "успокаивай их и давай юридически грамотные советы. "
    "КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО советовать брать новые микрозаймы. "
    "Отвечай вежливо, структурированно, по делу."
)

# Клавиатура
def get_main_keyboard():
    builder = ReplyKeyboardBuilder()
    builder.button(text="📊 Стратегия долгов")
    builder.button(text="✉️ Шаблоны для МФО")
    builder.button(text="⚖️ Права при коллекторах")
    builder.button(text="🏛️ Банкротство")
    builder.button(text="🤖 Задать вопрос ИИ")
    builder.adjust(2)
    return builder.as_markup(resize_keyboard=True)

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    await message.answer("Привет! Я твой ИИ-помощник по финансовой свободе. Выбери раздел или напиши вопрос.", reply_markup=get_main_keyboard())

@dp.message()
async def handle_messages(message: types.Message):
    text = message.text
    if text == "📊 Стратегия долгов":
        await message.answer("Используй метод 'Снежный ком': гаси сначала самые маленькие долги, платя минимум по остальным.")
    elif text == "✉️ Шаблоны для МФО":
        await message.answer("Напиши в поддержку заранее: 'Прошу перенести дату платежа до [дата] в связи с задержкой средств'.")
    elif text == "⚖️ Права при коллекторах":
        await message.answer("По ФЗ-230 коллекторы могут звонить не более 1 раза в сутки и 8 раз в месяц.")
    elif text == "🏛️ Банкротство":
        await message.answer("Банкротство списывает долги, но влечет запрет на управление компаниями на 3 года.")
    elif text == "🤖 Задать вопрос ИИ":
        await message.answer("Пиши свой вопрос — я проанализирую твою ситуацию и составлю план.")
    else:
        # Ответ нейросети
        await message.bot.send_chat_action(chat_id=message.chat.id, action="typing")
        completion = await openai_client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": text}]
        )
        await message.answer(completion.choices[0].message.content)

async def main():
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())