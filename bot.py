import os
import asyncio
import logging
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from openai import OpenAI
from flask import Flask
import threading

# Настройка логирования
logging.basicConfig(level=logging.INFO)

# Получаем токен Telegram из переменных окружения
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
if not TELEGRAM_TOKEN:
    raise ValueError("Не найден TELEGRAM_TOKEN в переменных окружения!")

# Инициализация клиента OpenAI (будет использовать OPENAI_API_KEY или PROXYAPI_TOKEN из окружения)
# Если вы используете ProxyAPI, укажите base_url (например: base_url="https://api.proxyapi.ru/openai/v1")
openai_client = OpenAI(
    api_key=os.getenv("OPENAI_API_KEY") or os.getenv("PROXYAPI_TOKEN")
)

bot = Bot(token=TELEGRAM_TOKEN)
dp = Dispatcher()

# Хендлер на команду /start
@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    await message.answer(
        "Привет! Я твой финансовый помощник. "
        "Готов помочь тебе разобраться с бюджетом и финансовыми трудностями. Напиши мне свой вопрос!"
    )

# Хендлер на любые текстовые сообщения (общение с AI)
@dp.message()
async def handle_message(message: types.Message):
    # Показываем статус набора текста, пока думает нейросеть
    await message.bot.send_chat_action(chat_id=message.chat.id, action="typing")
    
    try:
        # Запрос к OpenAI / ProxyAPI
        response = openai_client.chat.completions.create(
            model="gpt-4o-mini",  # Можете поменять на нужную модель
            messages=[
                {"role": "system", "content": "Ты помогаешь людям справляться с финансовыми трудностями, даешь полезные и практичные советы по экономии и управлению бюджетом."},
                {"role": "user", "content": message.text}
            ]
        }
        answer = response.choices[0].message.content
        await message.answer(answer)
    except Exception as e:
        logging.error(f"Ошибка при обращении к ИИ: {e}")
        await message.answer("Извините, произошла ошибка при обработке вашего запроса. Попробуйте позже.")


# --- МИНИ-СЕРВЕР ДЛЯ RENDER (РЕШЕНИЕ ПРОБЛЕМЫ С ПОРТАМИ) ---
app = Flask(__name__)

@app.route('/')
def home():
    return "Debt Bot is running and active!"

def run_web_server():
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
# -----------------------------------------------------------


async def main():
    # Запускаем веб-сервер в отдельном потоке, чтобы Render видел открытый порт
    server_thread = threading.Thread(target=run_web_server, daemon=True)
    server_thread.start()
    
    logging.info("Веб-сервер запущен.")
    
    # Запуск бота (Long Polling)
    await dp.start_polling(bot)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logging.info("Бот остановлен.")