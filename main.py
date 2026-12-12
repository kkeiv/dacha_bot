import asyncio
import os
import re
import requests
from bs4 import BeautifulSoup
from datetime import datetime
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv

# Загрузка переменных окружения
load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
SITE_COOKIE = os.getenv("SITE_COOKIE", "")

# Инициализация бота и диспетчера
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# Хранилище зарегистрированных пользователей (в реальном проекте лучше БД)
registered_users = set()

# Конфигурация
TARGET_URL = "https://temp.knkrf.ru/dashboard/"
CHECK_INTERVAL_MINUTES = 10
THRESHOLD_TEMP = 5.0

# Хранилище для накопления температур за час
hourly_temps = []

# --- ФУНКЦИЯ ПАРСИНГА СТРАНИЦЫ ---
def fetch_outdoor_temp():
    """
    Заходит на страницу и извлекает температуру на улице для Garden_s.
    Возвращает float или None.
    """
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Cookie": SITE_COOKIE
    }
    
    try:
        response = requests.get(TARGET_URL, headers=headers, timeout=10)
        if response.status_code != 200:
            print(f"[!] Ошибка доступа к сайту: HTTP {response.status_code}")
            return None
            
        soup = BeautifulSoup(response.text, "html.parser")
        
        # --- НАСТРОЙКА ПАРСИНГА (АДАПТИРУЙТЕ ПОД РЕАЛЬНЫЙ HTML) ---
        # Поскольку сайт отдаёт 404, ниже приведён пример логики для скриншота.
        # Вам нужно будет заменить поиск на актуальные CSS-селекторы или регулярные выражения.
        
        # Пример: ищем блок, содержащий "Garden_s"
        garden_block = soup.find(string=re.compile("Garden_s"))
        if not garden_block:
            print("[!] Не удалось найти устройство Garden_s на странице.")
            return None
            
        # Пример: находим родительский контейнер и внутри ищем "Температура на улице"
        parent = garden_block.find_parent()
        if not parent:
            return None
            
        # Используем регулярное выражение для поиска числа после "Температура на улице:"
        text_content = parent.get_text()
        match = re.search(r"Температура на улице:\s*(-?\d+\.?\d*)", text_content)
        
        if match:
            temp = float(match.group(1))
            print(f"[{datetime.now().strftime('%H:%M')}] Получена температура: {temp}°C")
            return temp
        else:
            print("[!] Не удалось извлечь температуру из текста.")
            return None

    except Exception as e:
        print(f"[!] Ошибка при запросе: {e}")
        return None

# --- ФУНКЦИЯ РАССЫЛКИ ---
async def broadcast_to_users(text: str):
    """Отправляет сообщение всем зарегистрированным пользователям."""
    if not registered_users:
        print("[i] Нет зарегистрированных пользователей для рассылки.")
        return
        
    print(f"[i] Отправка сообщения {len(registered_users)} пользователям...")
    for user_id in list(registered_users):
        try:
            await bot.send_message(chat_id=user_id, text=text, parse_mode="HTML")
        except Exception as e:
            print(f"[!] Не удалось отправить сообщение пользователю {user_id}: {e}")

# --- ЗАДАЧА: ОПРОС КАЖДЫЕ 10 МИНУТ ---
async def poll_sensor():
    temp = fetch_outdoor_temp()
    if temp is None:
        return

    # Сохраняем для часовой статистики
    hourly_temps.append(temp)

    # Проверка порогового значения
    if temp < THRESHOLD_TEMP:
        warning_msg = (
            f"🚨 <b>СРОЧНОЕ ПРЕДУПРЕЖДЕНИЕ!</b> 🚨\n\n"
            f"Температура на улице (Garden_s) упала ниже порога!\n"
            f"Текущее значение: <b>{temp}°C</b>\n"
            f"Порог: {THRESHOLD_TEMP}°C"
        )
        await broadcast_to_users(warning_msg)

# --- ЗАДАЧА: ОТЧЕТ КАЖДЫЙ ЧАС ---
async def hourly_report():
    global hourly_temps
    
    if not hourly_temps:
        print("[i] Нет данных для часового отчёта (опрос не дал результатов).")
        return

    # Вычисляем статистику за час
    min_temp = min(hourly_temps)
    max_temp = max(hourly_temps)
    avg_temp = sum(hourly_temps) / len(hourly_temps)
    
    # Формируем сообщение
    total_users = len(registered_users)
    report_text = (
        f"📊 <b>Ежечасный отчёт по температуре</b>\n"
        f"Устройство: <b>Garden_s</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🌡 Текущая (последняя): {hourly_temps[-1]}°C\n"
        f"📉 Мин: {min_temp}°C\n"
        f"📈 Макс: {max_temp}°C\n"
        f"📊 Средняя: {avg_temp:.1f}°C\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"👥 Пользователей в боте: <b>{total_users}</b>"
    )
    
    await broadcast_to_users(report_text)
    
    # Очищаем список для следующего часа
    hourly_temps = []

# --- ОБРАБОТЧИКИ КОМАНД ---
@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    user_id = message.from_user.id
    if user_id not in registered_users:
        registered_users.add(user_id)
        await message.answer(f"✅ Вы успешно зарегистрированы! (Всего пользователей: {len(registered_users)})")
    else:
        await message.answer("Вы уже зарегистрированы в системе.")

@dp.message(Command("test"))
async def cmd_test(message: types.Message):
    # Отправляем сообщение "печатает...", чтобы пользователь видел, что бот работает
    await message.bot.send_chat_action(chat_id=message.chat.id, action="typing")
    
    # Так как requests.get блокирует поток, вызываем его в отдельном потоке
    temp = await asyncio.to_thread(fetch_outdoor_temp)
    
    if temp is not None:
        response_text = f"Я бот, я работаю. Сейчас температура - {temp}."
    else:
        response_text = "Я бот, я работаю. Но, к сожалению, не удалось получить данные о температуре с сайта. Проверьте логи."
        
    await message.answer(response_text)

# --- ГЛАВНАЯ ФУНКЦИЯ ---
async def main():
    # Инициализация планировщика
    scheduler = AsyncIOScheduler()
    
    # Задача 1: Опрос каждые 10 минут
    scheduler.add_job(poll_sensor, "interval", minutes=CHECK_INTERVAL_MINUTES, id="poll_sensor")
    
    # Задача 2: Отчёт раз в час (запускается в начале каждого часа)
    # Внимание: Если бот запущен не в 00 минут, первый отчёт будет через час.
    # Для теста можно использовать "minutes=1", но для продакшена лучше "cron" или "interval"
    scheduler.add_job(hourly_report, "cron", minute=0, id="hourly_report")
    
    scheduler.start()
    
    print("🤖 Бот запущен. Ожидание данных...")
    
    # Запуск бота
    await dp.start_polling(bot)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Бот остановлен.")