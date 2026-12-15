import argparse
import asyncio
import getpass
import os
import re
import sys
from pathlib import Path

import logging
from time import perf_counter
from storage import initialize


ROOT = Path(__file__).resolve().parent
TOKEN_FORMAT = re.compile(r"[0-9]+:[A-Za-z0-9_-]+")
CONFIG_KEYS = {"TELEGRAM_BOT_TOKEN", "DOLGI_DB"}


def read_config(path):
    settings = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, separator, value = line.partition("=")
            key = key.strip()
            if separator and key in CONFIG_KEYS:
                settings[key] = value.strip()
    return settings


def read_token():
    if os.name == "nt":
        print("Для вставки токена в cmd нажмите правую кнопку мыши или Shift+Insert.")
    while True:
        token = getpass.getpass("Токен от BotFather: ").strip()
        if TOKEN_FORMAT.fullmatch(token):
            return token
        print("Вставьте токен целиком, вместе с цифрами и двоеточием.")


def main():
    parser = argparse.ArgumentParser(description="Telegram-бот «Счётчик долгов»")
    parser.add_argument("--chat-only", action="store_true", help=argparse.SUPPRESS)
    parser.parse_args()
    config = read_config(ROOT / ".env")
    token = os.environ.get("TELEGRAM_BOT_TOKEN", config.get("TELEGRAM_BOT_TOKEN", "")).strip()
    if not token and sys.stdin.isatty():
        try:
            token = read_token()
        except (EOFError, KeyboardInterrupt):
            parser.exit(1, "\nЗапуск отменён.\n")
    if not token:
        parser.error("Укажите TELEGRAM_BOT_TOKEN в файле .env или в переменной окружения.")
    if not TOKEN_FORMAT.fullmatch(token):
        parser.error("В TELEGRAM_BOT_TOKEN должен быть полный токен от BotFather.")
    default_db = ROOT / "subjects.sqlite3"
    database = str(Path(os.environ.get("DOLGI_DB", config.get("DOLGI_DB") or default_db)))
    logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s")
    started = perf_counter()
    print("Loading aiogram...", flush=True)
    from bot import Bot
    initialize(database)
    print(f"Connecting to Telegram... ({perf_counter() - started:.2f} s)", flush=True)
    try:
        asyncio.run(Bot(token, database).run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
