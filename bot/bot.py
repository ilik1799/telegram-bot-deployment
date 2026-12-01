"""Telegram-бот стажировки ResearchLab.

Ищет email-адреса и номера телефонов в тексте и записывает найденное
в базу PostgreSQL, выводит данные из базы и логи репликации с Master,
проверяет сложность пароля, собирает сведения о Linux-сервере по SSH.
"""

import asyncio
import html
import logging
import os
import re
import sys
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import paramiko
import psycopg
from dotenv import load_dotenv
from telegram import (
    BotCommand,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    Update,
)
from telegram.error import NetworkError
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

load_dotenv()
TOKEN = os.getenv("TOKEN")
RM_HOST = os.getenv("RM_HOST")
RM_PORT = os.getenv("RM_PORT")
RM_USER = os.getenv("RM_USER")
RM_PASSWORD = os.getenv("RM_PASSWORD")
DB_HOST = os.getenv("DB_HOST")
DB_PORT = os.getenv("DB_PORT")
DB_USER = os.getenv("DB_USER")
DB_PASSWORD_FILE = os.getenv("DB_PASSWORD_FILE")
DB_PASSWORD = (
    Path(DB_PASSWORD_FILE).read_text(encoding="utf-8").strip()
    if DB_PASSWORD_FILE
    else os.getenv("DB_PASSWORD")
)
DB_DATABASE = os.getenv("DB_DATABASE")
REPL_LOG_PATH = Path(os.getenv("REPL_LOG_PATH", "/var/log/pr6-postgres/postgresql.log"))
TOKEN_NAMES = (
    "TOKEN",
    "RM_HOST",
    "RM_PORT",
    "RM_USER",
    "RM_PASSWORD",
    "DB_HOST",
    "DB_PORT",
    "DB_USER",
    "DB_PASSWORD",
    "DB_DATABASE",
)
Server = tuple[str | None, str | int | None, str | None, str | None]
Answer = Callable[
    [Update, ContextTypes.DEFAULT_TYPE], Coroutine[Any, Any, int | str]
]
# Сервер мониторинга и Master базы, порт SSH на Master стандартный.
REMOTE_SERVER = (RM_HOST, RM_PORT, RM_USER, RM_PASSWORD)
LOG_FILE = "bot.log"
# Через прокси 5 секунд по умолчанию иногда не хватает.
TIMEOUT = 20
SSH_TIMEOUT = 10
DB_TIMEOUT = 10
# Лимит Telegram 4096, запас на экранирование.
MESSAGE_LIMIT = 3000
COMMANDS = (
    ("start", "приветствие"),
    ("help", "список команд"),
    ("find_email", "поиск email-адресов в тексте"),
    ("find_phone_number", "поиск номеров телефонов в тексте"),
    ("verify_password", "проверка сложности пароля"),
    ("get_release", "релиз системы"),
    ("get_uname", "архитектура, имя хоста, версия ядра"),
    ("get_uptime", "время работы"),
    ("get_df", "файловая система"),
    ("get_free", "оперативная память"),
    ("get_mpstat", "производительность"),
    ("get_w", "работающие пользователи"),
    ("get_auths", "последние 10 входов"),
    ("get_critical", "последние 5 критических событий"),
    ("get_ps", "запущенные процессы"),
    ("get_ss", "используемые порты"),
    ("get_apt_list", "установленные пакеты"),
    ("get_services", "запущенные сервисы"),
    ("get_repl_logs", "логи репликации с Master"),
    ("get_emails", "email-адреса из базы данных"),
    ("get_phone_numbers", "номера телефонов из базы данных"),
)
LINUX_COMMANDS = {
    "get_release": "lsb_release -a",
    "get_uname": "uname -nmr",
    "get_uptime": "uptime",
    "get_df": "df -h",
    "get_free": "free -h",
    "get_mpstat": "mpstat 1 1",
    # Утилита w обрезает имя пользователя до 8 символов.
    "get_w": "PROCPS_USERLEN=32 w",
    # Утилита last не видит входы без терминала.
    "get_auths": "journalctl -u ssh --no-pager -n 10 -g Accepted",
    "get_critical": "journalctl -p crit -n 5 --no-pager",
    "get_ps": "ps aux",
    "get_ss": "ss -tuln",
    "get_services": (
        "systemctl list-units --type=service --state=running --no-pager"
    ),
}
# Запуск и остановка репликации, готовность к приёму соединений.
REPL_LOG_PATTERN = re.compile(
    r"replication|ready to accept connections|shut.*down", re.IGNORECASE
)
SELECT_QUERIES = {
    "get_emails": """
SELECT id,
       email
FROM emails
ORDER BY id;
""",
    "get_phone_numbers": """
SELECT id,
       phone_number
FROM phone_numbers
ORDER BY id;
""",
}
INSERT_QUERIES = {
    "find_email": """
INSERT INTO emails (email)
VALUES (%s);
""",
    "find_phone_number": """
INSERT INTO phone_numbers (phone_number)
VALUES (%s);
""",
}
EMPTY_TABLE_TEXTS = {
    "get_emails": "В базе нет email-адресов",
    "get_phone_numbers": "В базе нет номеров телефонов",
}
PROMPTS = {
    "find_email": "Введите текст для поиска email-адресов:",
    "find_phone_number": "Введите текст для поиска номеров телефонов:",
    "verify_password": "Введите пароль для проверки:",
    "get_apt_list": (
        "Введите название пакета или «все» для списка всех пакетов:"
    ),
}
SAVE_STATE = "save"
SAVE_KEYBOARD = ReplyKeyboardMarkup(
    [["Да", "Нет"]], one_time_keyboard=True, resize_keyboard=True
)
HELP_TEXT = "Команды бота:\n" + "\n".join(
    f"/{name} - {description}" for name, description in COMMANDS
)
# Адрес вида имя@домен, в домене хотя бы одна точка.
EMAIL_PATTERN = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# 8 или +7 и ещё 10 цифр, скобки, пробелы и дефисы необязательны.
PHONE_PATTERN = re.compile(
    r"(?<!\d)(?:\+7|8)[ -]?\(?\d{3}\)?[ -]?\d{3}[ -]?\d{2}[ -]?\d{2}(?!\d)",
    re.ASCII,
)
# От 8 символов: заглавная, строчная, цифра и спецсимвол.
PASSWORD_PATTERN = re.compile(
    r"(?=.*[A-Z])(?=.*[a-z])(?=.*\d)(?=.*[!@#$%^&*()]).{8,}",
    re.ASCII,
)
PACKAGE_PATTERN = re.compile(r"[a-z0-9][a-z0-9.+-]+")
logger = logging.getLogger(__name__)


class ServerConnectionError(Exception):
    """Ошибка подключения к серверу по SSH."""


def check_tokens() -> list[str]:
    """Получаем имена недостающих переменных окружения."""
    return [
        name for name in TOKEN_NAMES
        if not (DB_PASSWORD if name == "DB_PASSWORD" else os.getenv(name))
    ]


def run_ssh_command(command: str, server: Server = REMOTE_SERVER) -> str:
    """Выполняем команду на сервере по SSH."""
    host, port, user, password = server
    try:
        with paramiko.SSHClient() as client:
            client.load_system_host_keys()
            client.set_missing_host_key_policy(paramiko.RejectPolicy())
            client.connect(
                hostname=host,
                port=int(port),
                username=user,
                password=password,
                look_for_keys=False,
                allow_agent=False,
                timeout=SSH_TIMEOUT,
            )
            _, stdout, stderr = client.exec_command(
                command, timeout=SSH_TIMEOUT
            )
            output = stdout.read() + stderr.read()
    except (paramiko.SSHException, OSError) as error:
        raise ServerConnectionError(f"Ошибка SSH: {error}") from error
    return output.decode("utf-8", errors="replace").strip()


def connect_db() -> psycopg.Connection:
    """Подключаемся к базе данных на Master."""
    # Асинхронный psycopg на Windows несовместим с циклом PTB.
    return psycopg.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        dbname=DB_DATABASE,
        connect_timeout=DB_TIMEOUT,
    )


def select_rows(query: str) -> list[tuple[int, str]]:
    """Получаем строки таблицы из базы данных."""
    with connect_db() as connection, connection.cursor() as cursor:
        cursor.execute(query)
        return cursor.fetchall()


def insert_values(query: str, values: list[str]) -> None:
    """Записываем найденные значения в базу данных."""
    with connect_db() as connection, connection.cursor() as cursor:
        cursor.executemany(query, [(value,) for value in values])
        connection.commit()


def get_command_name(update: Update) -> str:
    """Получаем имя команды из сообщения без / и имени бота."""
    command = update.message.text.split()[0]
    # PTB принимает команды в любом регистре, а в словаре они строчные.
    return command[1:].split("@")[0].lower()


async def send_in_parts(update: Update, text: str) -> None:
    """Отправляем вывод частями, не разрывая строки."""
    parts = [""]
    for line in text.splitlines(keepends=True):
        if len(parts[-1]) + len(line) > MESSAGE_LIMIT:
            parts.append("")
        parts[-1] += line
    for number, part in enumerate(parts):
        if number:
            await asyncio.sleep(1)
        escaped = html.escape(part)
        await update.message.reply_text(
            f"<pre>{escaped}</pre>", parse_mode="HTML"
        )


async def error_handler(
    update: object, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Логируем ошибки, возникшие при обработке сообщений."""
    if isinstance(context.error, NetworkError):
        logger.warning("Сетевая ошибка: %s", context.error)
        return
    logger.error("Ошибка при обработке сообщения", exc_info=context.error)


async def post_init(application: Application) -> None:
    """Регистрируем команды в меню Telegram."""
    await application.bot.set_my_commands(
        [BotCommand(name, description) for name, description in COMMANDS]
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Приветствуем пользователя по имени."""
    user = update.effective_user
    logger.info("Команда /start, пользователь %s", user.id)
    await update.message.reply_text(f"Привет, {user.full_name}!")


async def help_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Отправляем список команд."""
    await update.message.reply_text(HELP_TEXT)


async def ask_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> str:
    """Запрашиваем у пользователя текст для команды."""
    name = get_command_name(update)
    context.user_data["command"] = name
    await update.message.reply_text(PROMPTS[name])
    return name


async def offer_to_save(
    update: Update, context: ContextTypes.DEFAULT_TYPE, found: list[str]
) -> str:
    """Выводим найденное и предлагаем записать его в базу данных."""
    # Повторы в одном тексте записываем один раз.
    found = list(dict.fromkeys(found))
    context.user_data["found"] = found
    reply = "\n".join(
        f"{number}. {value}" for number, value in enumerate(found, 1)
    )
    await update.message.reply_text(reply)
    await update.message.reply_text(
        "Записать найденное в базу данных?", reply_markup=SAVE_KEYBOARD
    )
    return SAVE_STATE


async def find_email(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int | str:
    """Ищем email-адреса в тексте пользователя."""
    emails = EMAIL_PATTERN.findall(update.message.text)
    logger.info("Поиск email, найдено: %s", len(emails))
    if not emails:
        await update.message.reply_text("Email-адреса не найдены")
        return ConversationHandler.END
    return await offer_to_save(update, context, emails)


async def find_phone_number(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int | str:
    """Ищем номера телефонов в тексте пользователя."""
    phones = PHONE_PATTERN.findall(update.message.text)
    logger.info("Поиск телефонов, найдено: %s", len(phones))
    if not phones:
        await update.message.reply_text("Номера телефонов не найдены")
        return ConversationHandler.END
    return await offer_to_save(update, context, phones)


async def save_found(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    """Записываем найденное в базу данных, если пользователь согласен."""
    found = context.user_data.pop("found", [])
    name = context.user_data.pop("command", "")
    if update.message.text.strip().lower() != "да":
        logger.info("Запись в базу отменена пользователем")
        await update.message.reply_text(
            "Запись отменена", reply_markup=ReplyKeyboardRemove()
        )
        return ConversationHandler.END
    try:
        await asyncio.to_thread(insert_values, INSERT_QUERIES[name], found)
    except psycopg.Error as error:
        logger.error("Ошибка записи в базу: %s", error)
        await update.message.reply_text(
            "Ошибка при записи в базу данных",
            reply_markup=ReplyKeyboardRemove(),
        )
        return ConversationHandler.END
    saved = len(found)
    logger.info("/%s: записано в базу %s", name, saved)
    await update.message.reply_text(
        f"Записано в базу данных: {saved}",
        reply_markup=ReplyKeyboardRemove(),
    )
    return ConversationHandler.END


async def verify_password(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    """Проверяем сложность пароля."""
    # Пароль в лог не пишем.
    if PASSWORD_PATTERN.fullmatch(update.message.text):
        logger.info("Проверка пароля: сложный")
        await update.message.reply_text("Пароль сложный")
    else:
        logger.info("Проверка пароля: простой")
        await update.message.reply_text("Пароль простой")
    return ConversationHandler.END


async def send_server_output(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Отправляем пользователю сведения о сервере."""
    name = get_command_name(update)
    logger.info("Команда /%s, пользователь %s", name, update.effective_user.id)
    try:
        output = await asyncio.to_thread(run_ssh_command, LINUX_COMMANDS[name])
    except ServerConnectionError as error:
        logger.error(error)
        await update.message.reply_text("Нет подключения к серверу")
        return
    logger.info("Ответ сервера на /%s: %s символов", name, len(output))
    await send_in_parts(update, output or "Команда ничего не вывела")


def read_repl_logs() -> str:
    """Читаем последние записи журнала PostgreSQL о репликации."""
    from collections import deque

    with REPL_LOG_PATH.open(encoding="utf-8", errors="replace") as log:
        lines = deque(
            (line.rstrip() for line in log if REPL_LOG_PATTERN.search(line)),
            maxlen=20,
        )
    return "\n".join(lines)


async def get_repl_logs(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Отправляем логи репликации с Master."""
    logger.info(
        "Команда /get_repl_logs, пользователь %s", update.effective_user.id
    )
    try:
        output = await asyncio.to_thread(read_repl_logs)
    except OSError as error:
        logger.error("Ошибка чтения журнала PostgreSQL: %s", error)
        await update.message.reply_text("Журнал PostgreSQL недоступен")
        return
    logger.info("Логи репликации: %s символов", len(output))
    await send_in_parts(update, output or "Записей о репликации нет")


async def send_table(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Отправляем содержимое таблицы из базы данных."""
    name = get_command_name(update)
    logger.info("Команда /%s, пользователь %s", name, update.effective_user.id)
    try:
        rows = await asyncio.to_thread(select_rows, SELECT_QUERIES[name])
    except psycopg.OperationalError as error:
        logger.error("Нет подключения к базе: %s", error)
        await update.message.reply_text("Нет подключения к базе данных")
        return
    except psycopg.Error as error:
        logger.error("Ошибка чтения из базы: %s", error)
        await update.message.reply_text("Ошибка при чтении из базы данных")
        return
    logger.info("/%s: строк в таблице %s", name, len(rows))
    if not rows:
        await update.message.reply_text(EMPTY_TABLE_TEXTS[name])
        return
    await send_in_parts(
        update, "\n".join(f"{row_id}. {value}" for row_id, value in rows)
    )


async def get_apt_list(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    """Выводим все пакеты или сведения об одном пакете."""
    package = update.message.text.strip().lower()
    if package == "все":
        command = "apt list --installed 2>/dev/null"
    elif PACKAGE_PATTERN.fullmatch(package):
        command = f"dpkg -s {package} 2>/dev/null"
    else:
        logger.warning("Некорректное название пакета")
        await update.message.reply_text("Некорректное название пакета")
        return ConversationHandler.END
    logger.info("Команда /get_apt_list: %s", package)
    try:
        output = await asyncio.to_thread(run_ssh_command, command)
    except ServerConnectionError as error:
        logger.error(error)
        await update.message.reply_text("Нет подключения к серверу")
        return ConversationHandler.END
    if not output:
        await update.message.reply_text(f"Пакет {package} не установлен")
        return ConversationHandler.END
    await send_in_parts(update, output)
    return ConversationHandler.END


def make_dialog(command: str, answer: Answer) -> ConversationHandler:
    """Собираем диалог: команда, запрос текста, ответ."""
    text_filter = filters.TEXT & ~filters.COMMAND
    return ConversationHandler(
        entry_points=[CommandHandler(command, ask_text)],
        states={
            command: [MessageHandler(text_filter, answer)],
            SAVE_STATE: [MessageHandler(text_filter, save_found)],
        },
        fallbacks=[],
    )


def main() -> None:
    """Запускаем бота."""
    missing = check_tokens()
    if missing:
        logger.critical(
            "Отсутствуют переменные окружения: %s", ", ".join(missing)
        )
        sys.exit("Нет переменных окружения, бот остановлен")
    application = (
        Application.builder()
        .token(TOKEN)
        .connect_timeout(TIMEOUT)
        .read_timeout(TIMEOUT)
        .get_updates_connect_timeout(TIMEOUT)
        .get_updates_read_timeout(TIMEOUT)
        .post_init(post_init)
        .build()
    )
    for command, answer in (
        ("find_email", find_email),
        ("find_phone_number", find_phone_number),
        ("verify_password", verify_password),
        ("get_apt_list", get_apt_list),
    ):
        application.add_handler(make_dialog(command, answer))
    application.add_handler(
        CommandHandler(list(LINUX_COMMANDS), send_server_output)
    )
    application.add_handler(CommandHandler("get_repl_logs", get_repl_logs))
    application.add_handler(CommandHandler(list(SELECT_QUERIES), send_table))
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_error_handler(error_handler)
    logger.info("Бот запущен")
    application.run_polling()


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s, %(levelname)s, %(message)s",
        handlers=[
            logging.FileHandler(LOG_FILE, encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )
    # Без этого httpx пишет в лог адреса запросов вместе с токеном.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("paramiko").setLevel(logging.WARNING)
    main()
