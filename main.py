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
SITE_LOGIN = os.getenv("SITE_LOGIN")
SITE_PASSWORD = os.getenv("SITE_PASSWORD")

# Инициализация бота и диспетчера
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# Хранилище зарегистрированных пользователей (в реальном проекте лучше БД)
registered_users = set()

# Конфигурация
BASE_URL = "https://temp.knkrf.ru"
LOGIN_URL = f"{BASE_URL}/login/"          # Уточните по вкладке Network (может быть /accounts/login/)
TARGET_URL = f"{BASE_URL}/dashboard"      # Без слэша на конце!
CHECK_INTERVAL_MINUTES = 10
THRESHOLD_TEMP = 5.0

# Хранилище для накопления температур за час
hourly_temps = []

# Глобальная сессия (сохраняет cookie между запросами)
session = requests.Session()
session.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Referer": TARGET_URL,
})

def auto_login() -> bool:
    """Автоматический вход на сайт и сохранение Cookie в session."""
    print("[i] Попытка автоматического входа на сайт...")
    try:
        # 1. Сначала открываем страницу логина, чтобы получить CSRF-токен (если он есть)
        login_page = session.get(LOGIN_URL, timeout=10)
        soup = BeautifulSoup(login_page.text, "html.parser")

        # Собираем все скрытые поля формы (например, csrfmiddlewaretoken)
        form_data = {
            inp.get("name"): inp.get("value", "")
            for inp in soup.find_all("input", type="hidden")
            if inp.get("name")
        }

        # 2. Добавляем логин и пароль (имена полей проверьте в DevTools -> Payload)
        form_data.update({
            "username": SITE_LOGIN,
            "password": SITE_PASSWORD,
        })

        # 3. Отправляем POST-запрос на вход
        resp = session.post(LOGIN_URL, data=form_data, timeout=10, allow_redirects=True)

        # 4. Проверяем, что вход удался
        if "Please log in" in resp.text or "/login" in resp.url:
            print("[!] Автовход не удался: сайт всё ещё просит логин.")
            return False

        print("[+] Автовход выполнен успешно. Cookie обновлены.")
        return True

    except Exception as e:
        print(f"[!] Ошибка при автовходе: {e}")
        return False


def fetch_outdoor_temp(retry: int = 1):
    """Получает температуру на улице для Garden_s с автоперелогином при истечении сессии."""
    try:
        response = session.get(TARGET_URL, timeout=10, allow_redirects=True)

        # Если сайт вернул страницу входа или редирект на логин — сессия протухла
        if response.status_code != 200 or "Please log in" in response.text or "login" in response.url:
            print(f"[!] Сессия истекла или ошибка доступа (HTTP {response.status_code}, URL: {response.url})")
            if retry > 0 and auto_login():
                return fetch_outdoor_temp(retry=retry - 1)
            return None

        soup = BeautifulSoup(response.text, "html.parser")

        # Ищем тег <strong> с текстом "Температура на улице"
        strong_tag = soup.find("strong", string=re.compile(r"Температура на улице", re.IGNORECASE))
        if not strong_tag:
            print("[!] Надпись 'Температура на улице' не найдена на странице.")
            return None

        # Берём родительский <li> и извлекаем число
        raw_text = strong_tag.parent.get_text(strip=True)
        match = re.search(r"(-?\d+\.?\d*)", raw_text)

        if match:
            temp = float(match.group(1))
            print(f"[{datetime.now().strftime('%H:%M')}] Температура: {temp}°C")
            return temp
        else:
            print(f"[!] Не удалось извлечь число из текста: {raw_text}")
            return None

    except Exception as e:
        print(f"[!] Ошибка запроса: {e}")
        return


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