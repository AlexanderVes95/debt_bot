import asyncio
import logging
import os
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.utils.keyboard import ReplyKeyboardBuilder
from openai import AsyncOpenAI

# Настройка логирования
logging.basicConfig(level=logging.INFO)

# Получение ключей из настроек Render (Environment Variables)
TOKEN = os.environ.get("TELEGRAM_TOKEN")
PROXY_KEY = os.environ.get("PROXYAPI_KEY")

bot = Bot(token=TOKEN)
dp = Dispatcher()

openai_client = AsyncOpenAI(
    api_key=PROXY_KEY, 
    base_url="https://api.proxyapi.ru/openai/v1"
)

SYSTEM_PROMPT = (
    "Ты — профессиональный финансовый консультант по борьбе с долгами и микрозаймами. "
    "Твоя цель: помогать людям выходить из долговой ямы, давать структурированные советы по финансовой грамотности, "
    "объяснять юридические тонкости (например, ФЗ-230) и поддерживать психологически. "
    "КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО советовать брать новые микрозаймы или кредиты. "
    "Отвечай вежливо, четко и структурировано, используя списки там, где это необходимо."
)

# Хранилище истории диалогов
user_histories = {}

def get_main_keyboard():
    builder = ReplyKeyboardBuilder()
    builder.button(text="📊 Стратегия долгов")
    builder.button(text="✉️ Шаблоны для МФО")
    builder.button(text="⚖️ Права при коллекторах")
    builder.button(text="🏛️ Банкротство")
    builder.button(text="🔄 Сбросить диалог")
    builder.adjust(2)
    return builder.as_markup(resize_keyboard=True)

async def get_ai_response(user_id, prompt_text):
    # Добавляем сообщение пользователя в историю
    user_histories[user_id].append({"role": "user", "content": prompt_text})
    
    try:
        completion = await openai_client.chat.completions.create(
            model="gpt-4o-mini",
            messages=user_histories[user_id][-12:] # Память на 12 последних сообщений
        )
        response = completion.choices[0].message.content
        user_histories[user_id].append({"role": "assistant", "content": response})
        return response
    except Exception as e:
        logging.error(f"Ошибка ИИ: {e}")
        return "Извини, произошла временная ошибка. Попробуй отправить запрос еще раз."

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    user_histories[message.from_user.id] = [{"role": "system", "content": SYSTEM_PROMPT}]
    welcome_text = (
        "👋 Привет! Я твой личный финансовый консультант по борьбе с долгами.\n\n"
        "Я помогу тебе:\n"
        "✅ Составить план выхода из долговой ямы (методы 'Лавина' и 'Снежный ком').\n"
        "✅ Подготовить грамотные обращения в МФО.\n"
        "✅ Узнать, как законно защититься от коллекторов (ФЗ-230).\n"
        "✅ Разобраться в нюансах банкротства.\n\n"
        "Выбери тему в меню или напиши мне свою ситуацию — я проанализирую её и дам совет!"
    )
    await message.answer(welcome_text, reply_markup=get_main_keyboard())

@dp.message()
async def handle_messages(message: types.Message):
    user_id = message.from_user.id
    if user_id not in user_histories:
        user_histories[user_id] = [{"role": "system", "content": SYSTEM_PROMPT}]
    
    text = message.text
    await message.bot.send_chat_action(chat_id=message.chat.id, action="typing")# Логика кнопок
    if text == "📊 Стратегия долгов":
        response = await get_ai_response(user_id, "Расскажи подробно про методы 'Снежный ком' и 'Лавина' для закрытия долгов.")
    elif text == "✉️ Шаблоны для МФО":
        response = await get_ai_response(user_id, "Дай пример заявления в МФО о реструктуризации долга или переносе даты платежа.")
    elif text == "⚖️ Права при коллекторах":
        response = await get_ai_response(user_id, "Какие у меня есть законные права при общении с коллекторами согласно ФЗ-230?")
    elif text == "🏛️ Банкротство":
        response = await get_ai_response(user_id, "Объясни просто: что такое банкротство физлица, какие плюсы и риски?")
    elif text == "🔄 Сбросить диалог":
        user_histories[user_id] = [{"role": "system", "content": SYSTEM_PROMPT}]
        response = "Диалог сброшен. Начнем с чистого листа! Чем могу помочь?"
    else:
        # Ответ на любое другое сообщение пользователя
        response = await get_ai_response(user_id, text)
    
    await message.answer(response)

async def main():
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())