"""
Клиент для забора апдейтов из telegram-buffer.
Забирает накопленные сообщения, обрабатывает, подтверждает.
"""

import asyncio
import os
import sqlite3
import sys
from datetime import datetime, timezone

import httpx

# --- Конфигурация ---

BUFFER_URL = os.environ.get("BUFFER_URL", "").rstrip("/")
PICKUP_TOKEN = os.environ.get("PICKUP_TOKEN", "")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")

TELEGRAM_API = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.db")


def check_env():
    """Проверяем, что все переменные заданы."""
    missing = []
    if not BUFFER_URL:
        missing.append("BUFFER_URL")
    if not PICKUP_TOKEN:
        missing.append("PICKUP_TOKEN")
    if not TELEGRAM_BOT_TOKEN:
        missing.append("TELEGRAM_BOT_TOKEN")
    if missing:
        print(f"Ошибка: не заданы переменные окружения: {', '.join(missing)}")
        print("Скопируй .env.example в .env, заполни и экспортируй (source .env)")
        sys.exit(1)


# --- База данных ---

def init_db() -> sqlite3.Connection:
    """Создаём таблицы если их нет, возвращаем соединение."""
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS processed_updates (
            update_id INTEGER PRIMARY KEY,
            processed_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS clients (
            chat_id INTEGER PRIMARY KEY,
            first_seen TEXT NOT NULL,
            notes TEXT DEFAULT ''
        )
    """)
    conn.commit()
    return conn


def is_processed(conn: sqlite3.Connection, update_id: int) -> bool:
    """Проверяем, обрабатывали ли мы уже этот апдейт."""
    row = conn.execute(
        "SELECT 1 FROM processed_updates WHERE update_id = ?", (update_id,)
    ).fetchone()
    return row is not None


def mark_processed(conn: sqlite3.Connection, update_id: int):
    """Отмечаем апдейт как обработанный."""
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "INSERT OR IGNORE INTO processed_updates (update_id, processed_at) VALUES (?, ?)",
        (update_id, now),
    )
    conn.commit()


def remember_client(conn: sqlite3.Connection, chat_id: int, name: str):
    """Запоминаем клиента если видим его впервые."""
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "INSERT OR IGNORE INTO clients (chat_id, first_seen, notes) VALUES (?, ?, ?)",
        (chat_id, now, name),
    )
    conn.commit()


# --- HTTP: буфер и Telegram ---

async def pickup(http: httpx.AsyncClient) -> list[dict]:
    """Забираем все апдейты из буфера."""
    resp = await http.get(
        f"{BUFFER_URL}/pickup",
        headers={"Authorization": f"Bearer {PICKUP_TOKEN}"},
    )
    resp.raise_for_status()
    data = resp.json()
    return data.get("updates", [])


async def ack(http: httpx.AsyncClient, keys: list[str]):
    """Подтверждаем обработку апдейтов."""
    if not keys:
        return
    resp = await http.post(
        f"{BUFFER_URL}/ack",
        headers={"Authorization": f"Bearer {PICKUP_TOKEN}"},
        json={"keys": keys},
    )
    resp.raise_for_status()
    print(f"  ack: подтверждено {len(keys)} ключей")


async def send_message(http: httpx.AsyncClient, chat_id: int, text: str):
    """Отправляем сообщение через Telegram Bot API."""
    resp = await http.post(
        f"{TELEGRAM_API}/sendMessage",
        json={"chat_id": chat_id, "text": text},
    )
    resp.raise_for_status()


# --- Обработка апдейтов ---

async def handle_update(http: httpx.AsyncClient, conn: sqlite3.Connection, update: dict):
    """
    Обрабатываем один апдейт.
    Кидает исключение если что-то пошло не так — апдейт останется в буфере.
    """
    message = update.get("message")
    if not message:
        # Апдейт без message (edited_message, callback_query и т.д.) — пропускаем
        print(f"  апдейт {update.get('update_id')}: нет поля message, пропускаю")
        return

    chat_id = message["chat"]["id"]
    text = message.get("text", "")
    from_user = message.get("from", {})
    name = from_user.get("first_name", str(chat_id))

    # Запоминаем клиента
    remember_client(conn, chat_id, name)

    # Обработка команд
    if text.strip() == "/start":
        await send_message(
            http, chat_id,
            "Привет! Мастерская работает по будням, отвечу в течение дня."
        )
        print(f"  апдейт {update['update_id']}: /start от {name} (chat {chat_id})")
    else:
        await send_message(
            http, chat_id,
            f"Принял: {text}\nПосмотрю и вернусь с ответом."
        )
        print(f"  апдейт {update['update_id']}: сообщение от {name}: {text[:80]}")


async def run_session():
    """
    Одна сессия: забрать — обработать — подтвердить.
    Вызывается один раз за запуск (или по крону).
    """
    conn = init_db()
    keys_to_ack: list[str] = []

    async with httpx.AsyncClient(timeout=30) as http:
        # 1. Забираем апдейты
        entries = await pickup(http)
        print(f"Забрал {len(entries)} апдейтов из буфера")

        if not entries:
            print("Нечего обрабатывать")
            return

        # 2. Обрабатываем каждый
        for entry in entries:
            key = entry["key"]
            update = entry["value"]
            update_id = update.get("update_id")

            # Дедупликация: если уже обрабатывали — просто подтверждаем
            if update_id and is_processed(conn, update_id):
                print(f"  апдейт {update_id}: уже обработан, отправляю ack")
                keys_to_ack.append(key)
                continue

            try:
                await handle_update(http, conn, update)
                if update_id:
                    mark_processed(conn, update_id)
                keys_to_ack.append(key)
            except Exception as exc:
                # Не добавляем в ack — останется в буфере до следующего запуска
                print(f"  ОШИБКА при обработке апдейта {update_id}: {exc}")

        # 3. Подтверждаем успешные
        await ack(http, keys_to_ack)

    processed = len(keys_to_ack)
    failed = len(entries) - processed
    print(f"Итого: обработано {processed}, ошибок {failed}")
    conn.close()


def main():
    check_env()
    print(f"--- Сессия {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ---")
    asyncio.run(run_session())
    print("--- Готово ---\n")


if __name__ == "__main__":
    main()
