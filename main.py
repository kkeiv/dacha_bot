import asyncio
import os
import re
import requests
from bs4 import BeautifulSoup
from datetime import datetime
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
SITE_LOGIN = os.getenv("SITE_LOGIN")
SITE_PASSWORD = os.getenv("SITE_PASSWORD")

BASE_URL = "https://temp.knkrf.ru"
LOGIN_URL = f"{BASE_URL}/login"       # ВАЖНО: без слэша на конце!
TARGET_URL = f"{BASE_URL}/dashboard"  # ВАЖНО: тоже без слэша!

THRESHOLD_TEMP = 5.0
CHECK_INTERVAL_MINUTES = 10

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
registered_users = set()
hourly_temps = []

# Глобальная сессия — сама хранит и обновляет session-cookie
session = requests.Session()
session.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
})


def auto_login() -> bool:
    """Автоматический вход на сайт по логину и паролю."""
    print("[i] Автовход: открываю /login ...")
    session.cookies.clear()

    try:
        # 1. GET /login — получаем csrf_token и начальную session-cookie
        login_page = session.get(LOGIN_URL, timeout=10)
        if login_page.status_code != 200:
            print(f"[!] GET {LOGIN_URL} вернул HTTP {login_page.status_code}")
            return False

        soup = BeautifulSoup(login_page.text, "html.parser")
        csrf_input = soup.find("input", {"name": "csrf_token"})
        if not csrf_input or not csrf_input.get("value"):
            print("[!] На странице /login не найден csrf_token")
            return False

        form_data = {
            "csrf_token": csrf_input["value"],
            "username": SITE_LOGIN,
            "password": SITE_PASSWORD,
        }

        # Если на странице есть другие hidden-поля — тоже добавим
        for inp in soup.find_all("input", type="hidden"):
            name = inp.get("name")
            if name and name not in form_data:
                form_data[name] = inp.get("value", "")

        # 2. POST /login
        resp = session.post(
            LOGIN_URL,
            data=form_data,
            headers={
                "Referer": LOGIN_URL,
                "Origin": BASE_URL,
            },
            timeout=10,
            allow_redirects=True,
        )

        print(f"[i] POST /login -> HTTP {resp.status_code}, URL: {resp.url}")

        # Если остались на странице входа — смотрим flash-сообщение
        if "Вход в систему" in resp.text or "/login" in resp.url:
            soup_resp = BeautifulSoup(resp.text, "html.parser")
            flash = soup_resp.find(class_="flash-message")
            if flash:
                print(f"[!] Сайт ответил: {flash.get_text(strip=True)}")
            else:
                print("[!] Автовход не удался (остались на странице входа).")
            return False

        print("[+] Автовход выполнен успешно.")
        return True

    except Exception as e:
        print(f"[!] Ошибка автовхода: {e}")
        return False


def fetch_outdoor_temp(retry: int = 1):
    """Берёт температуру на улице для устройства Garden_s."""
    try:
        response = session.get(TARGET_URL, timeout=10, allow_redirects=True)

        # Если сессия протухла или нас перекинуло на логин — перелогиниваемся
        if (
            response.status_code != 200
            or "Вход в систему" in response.text
            or "Please log in" in response.text
            or "/login" in response.url
        ):
            print(f"[!] Сессия недействительна (HTTP {response.status_code}, URL: {response.url})")
            if retry > 0 and auto_login():
                return fetch_outdoor_temp(retry=retry - 1)
            return None

        soup = BeautifulSoup(response.text, "html.parser")

        # Ищем именно карточку Garden_s, чтобы не взять температуру другого устройства
        target_tile = None
        for tile in soup.find_all("div", class_="device-tile"):
            if "Garden_s" in tile.get_text():
                target_tile = tile
                break

        if target_tile is None:
            print("[!] Карточка Garden_s не найдена, ищу по всей странице...")
            target_tile = soup

        strong_tag = target_tile.find(
            "strong", string=re.compile(r"Температура на улице", re.IGNORECASE)
        )
        if not strong_tag:
            print("[!] Надпись 'Температура на улице' не найдена.")
            return None

        # Родитель <li> содержит строку вида: Температура на улице: " 20.3"
        raw_text = strong_tag.parent.get_text(strip=True)
        match = re.search(r"(-?\d+(?:\.\d+)?)", raw_text)

        if match:
            temp = float(match.group(1))
            print(f"[{datetime.now().strftime('%H:%M')}] Температура на улице (Garden_s): {temp}°C")
            return temp
        else:
            print(f"[!] Не удалось вытащить число из текста: {raw_text}")
            return None

    except Exception as e:
        print(f"[!] Ошибка при запросе: {e}")
        return None


async def broadcast_to_users(text: str):
    for user_id in list(registered_users):
        try:
            await bot.send_message(chat_id=user_id, text=text, parse_mode="HTML")
        except Exception as e:
            print(f"[!] Не отправлено {user_id}: {e}")


async def poll_sensor():
    temp = await asyncio.to_thread(fetch_outdoor_temp)
    if temp is None:
        return

    hourly_temps.append(temp)

    if temp < THRESHOLD_TEMP:
        await broadcast_to_users(
            f"🚨 <b>СРОЧНОЕ ПРЕДУПРЕЖДЕНИЕ!</b>\n"
            f"Температура на улице (Garden_s): <b>{temp}°C</b>\n"
            f"Порог: {THRESHOLD_TEMP}°C"
        )


async def hourly_report():
    global hourly_temps
    if not hourly_temps:
        return

    report = (
        f"📊 <b>Ежечасный отчёт (Garden_s)</b>\n"
        f"Текущая: {hourly_temps[-1]}°C\n"
        f"Мин: {min(hourly_temps)}°C | Макс: {max(hourly_temps)}°C\n"
        f"Пользователей в боте: <b>{len(registered_users)}</b>"
    )
    await broadcast_to_users(report)
    hourly_temps = []


@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    registered_users.add(message.from_user.id)
    await message.answer(f"✅ Вы зарегистрированы. Всего пользователей: {len(registered_users)}")


@dp.message(Command("test"))
async def cmd_test(message: types.Message):
    await message.bot.send_chat_action(chat_id=message.chat.id, action="typing")
    temp = await asyncio.to_thread(fetch_outdoor_temp)
    if temp is not None:
        await message.answer(f"Я бот, я работаю. Сейчас температура - {temp}.")
    else:
        await message.answer("Я бот, я работаю. Но температуру получить не удалось.")


async def main():
    scheduler = AsyncIOScheduler()
    scheduler.add_job(poll_sensor, "interval", minutes=CHECK_INTERVAL_MINUTES)
    scheduler.add_job(hourly_report, "cron", minute=0)
    scheduler.start()

    print("🤖 Бот запущен. Ожидание данных...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
    