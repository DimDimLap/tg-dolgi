import json
import logging
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html import escape
from itertools import groupby
from threading import Lock, Timer, current_thread
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4

from stats_card import DEFAULT_THEME, THEMES, THEME_GROUPS, render_card
from storage import (
    MAX_TASKS, change_subjects, chat_menu, chat_panel, chat_theme, claim_reminder,
    clear_chat_panel, complete_reminded_task, due_reminders, reminder_settings,
    save_chat_menu, save_chat_panel, save_chat_theme, save_reminder_hour,
    save_reminder_message, subjects,
)


LOG = logging.getLogger(__name__)
PAGE_SIZE = 6
MENU_REFRESH_DELAY = 0.45
DRAFT_STEPS = {"-5": -5, "-1": -1, "+1": 1, "+5": 5}
MOSCOW = timezone(timedelta(hours=3), "МСК")
REMINDER_HOURS = (12, 16, 19, 21)
REMINDER_LINES = (
    "Само не рассосётся. Уже проверяли.",
    "Так, а это мы на какое «потом» отложили?",
    "Есть разговор. По списку долгов.",
    "Сделка века: закрываешь одно, в списке на одно меньше.",
    "Открываем список. Без резких движений.",
    "План «не смотреть на долги» опять не сработал.",
    "Список всё помнит. Даже то, что ты уже забыл.",
    "Может, сегодня хотя бы одному долгу не повезёт.",
)
LOW_DEBT_LINES = (
    "Чемодан, вокзал, зачёт.",
    "Последние долги явно думают, что про них забыли.",
    "Список короткий. Оправдания, надеюсь, тоже.",
    "Ну что, закрываем лавочку?",
    "По долгам почти тишина. Почти.",
    "Долги на выход. Без права на апелляцию.",
    "Вот бы последний хвост оказался просто багом.",
    "Почти чисто. Можно уже отменять второй сезон.",
)
HIGH_DEBT_LINES = (
    "Ну и пиздец в списке. Начнём с одного.",
    "Долгов до хрена. Какой закрываем первым?",
    "Хьюстон, у нас пиздец с задачами.",
    "Хвосты охуели. Уже очередь заняли.",
    "Это фиаско. У списка долгов всё охуенно.",
    "Кто выпустил столько долгов без поводка?",
    "План «само рассосётся» пошёл нахрен. Вот первое задание.",
    "Бардак знатный. Одно задание сегодня уже уменьшит эту кучу.",
)
REMINDER_EXAMPLES = {
    "low": {"name": "Математика", "total": 10, "done": 9},
    "high": {"name": "Математика", "total": 18, "done": 3},
}
ONE_TASK_LINES = (
    "Уже закрыл? Отметь, и уберу из списка.",
    "Закрываем этот предмет?",
    "Если уже сдал, жми «Закрыл».",
    "Можно вычёркивать?",
    "Этот можно списать со счетов?",
    "Дело закрыто?",
    "Если готово, отметь его здесь.",
    "Поставить последнюю галочку?",
)
PRAISE_LINES = (
    "Часть уже закрыл. Хорошая работа.",
    "Остаток небольшой. Неплохо идёшь.",
    "Уже есть закрытые задания. Это дело.",
    "Хорошо идёшь. Можно дожать остаток.",
)


@dataclass
class SubjectDraft:
    name: str = ""
    total: int = 0
    done: int = 0


def button(text, command, style=None):
    result = {"text": text, "callback_data": command}
    if style:
        result["style"] = style
    return result


def subject_name(name):
    return " ".join(name.split())


def reminder_html(item, items, variant):
    remaining = item["total"] - item["done"]
    overall = sum(subject["total"] - subject["done"] for subject in items)
    name = escape(subject_name(item["name"]))
    lines = REMINDER_LINES
    status = f"Сделано {item['done']} из {item['total']} · осталось {remaining}"
    if overall <= 3:
        lines = LOW_DEBT_LINES
        if any(subject["done"] for subject in items):
            status += f"\n{PRAISE_LINES[variant % len(PRAISE_LINES)]}"
        else:
            status += "\nЧто вынес всё в список — уже дело."
    elif overall >= 10:
        lines = HIGH_DEBT_LINES
    if overall != remaining:
        status += f"\nПо всем предметам осталось {overall}."
    if remaining == 1:
        status += f"\n\n{ONE_TASK_LINES[variant]}"
    return f"<b>{lines[variant]}</b>\n\n<b>{name}</b>\n{status}"


def stats_pages(items):
    if not items:
        return ["Пока нет предметов."]

    def status(item):
        if item["done"] < item["total"]:
            return 0
        return 1 if item["total"] else 2

    ordered = sorted(items, key=lambda item: (status(item), item["done"] - item["total"]))
    headings = ("⏳ В работе", "✅ Закрыты", "📭 Без заданий")
    pages = []
    for offset in range(0, len(ordered), PAGE_SIZE):
        sections = []
        for group, group_items in groupby(ordered[offset:offset + PAGE_SIZE], key=status):
            entries = []
            for item in group_items:
                total, done = item["total"], item["done"]
                name = escape(subject_name(item["name"]))
                if total:
                    filled = (8 * done) // total
                    bar = "▰" * filled + "▱" * (8 - filled)
                    progress = f"{bar}  {done} из {total}"
                    if group == 0:
                        progress += f" · 🔸 осталось {total - done}"
                    entries.append(f"<b>{name}</b>\n{progress}")
                else:
                    entries.append(f"• {name}")
            sections.append(f"<b>{headings[group]}</b>\n\n" + "\n\n".join(entries))
        pages.append("\n\n".join(sections))
    return pages


class TelegramError(Exception):
    def __init__(self, method, description="", status=None):
        super().__init__(method)
        self.description = description.lower()
        self.status = status


class Bot:
    def __init__(self, token, database):
        self.api = f"https://api.telegram.org/bot{token}/"
        self.database = database
        self.adding = {}
        self.menu_lock = Lock()
        self.menu_updates_lock = Lock()
        self.menu_updates = {}
        self.menu_photos = {}
        self.callback_answers = ThreadPoolExecutor(max_workers=4, thread_name_prefix="callback-answer")

    def acknowledge(self, query_id):
        try:
            self.call("answerCallbackQuery", callback_query_id=query_id)
        except TelegramError:
            LOG.debug("Не удалось подтвердить нажатие кнопки.")

    def call(self, method, **params):
        photo = params.pop("photo", None)
        if isinstance(photo, bytes):
            boundary = uuid4().hex
            fields = [
                f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n'
                f'{json.dumps(value) if isinstance(value, dict) else value}\r\n'.encode()
                for key, value in params.items()
            ]
            fields.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="stats.jpg"\r\n'
                'Content-Type: image/jpeg\r\n\r\n'.encode()
            )
            fields.extend((photo, f"\r\n--{boundary}--\r\n".encode()))
            body = b"".join(fields)
            content_type = f"multipart/form-data; boundary={boundary}"
        else:
            if photo is not None:
                params["photo"] = photo
            body = json.dumps(params).encode()
            content_type = "application/json"
        request = Request(self.api + method, data=body, headers={"Content-Type": content_type})
        try:
            with urlopen(request, timeout=40) as response:
                body = json.load(response)
        except HTTPError as exc:
            with exc:
                description = ""
                if exc.code in (400, 409):
                    try:
                        description = json.load(exc).get("description", "").lower()
                    except (OSError, ValueError):
                        pass
                if method.startswith("editMessage") and "message is not modified" in description:
                    return None
            raise TelegramError(method, description, exc.code) from None
        except (URLError, OSError, ValueError):
            raise TelegramError(method) from None
        if not body.get("ok"):
            raise TelegramError(method)
        return body["result"]

    def setup(self):
        commands = [
            {"command": "start", "description": "Открыть счётчик долгов"},
            {"command": "stats", "description": "Показать остаток по предметам"},
            {"command": "theme", "description": "Выбрать тему картинки меню"},
            {"command": "reminders", "description": "Настроить напоминания о долгах"},
            {"command": "subjects", "description": "Открыть список предметов"},
            {"command": "add", "description": "Добавить предмет"},
            {"command": "cancel", "description": "Отменить добавление"},
        ]
        self.call("setMyCommands", commands=commands)
        self.call("setChatMenuButton", menu_button={"type": "commands"})

    def delete_message(self, chat_id, message_id):
        try:
            self.call("deleteMessage", chat_id=chat_id, message_id=message_id)
        except TelegramError:
            return False
        return True

    def replace_panel(self, chat_id, previous, kind, method, params):
        result = self.call(method, **params)
        save_chat_panel(self.database, chat_id, result["message_id"], kind)
        if previous:
            self.retire_panel(chat_id, previous[0])

    def retire_panel(self, chat_id, message_id):
        menu = chat_menu(self.database, chat_id)
        if menu and menu[0] == message_id:
            return
        if not self.delete_message(chat_id, message_id):
            try:
                self.call(
                    "editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                    reply_markup={"inline_keyboard": []},
                )
            except TelegramError:
                LOG.warning("Не удалось убрать кнопки со старого экрана.")

    def close_panel(self, chat_id):
        panel = chat_panel(self.database, chat_id)
        if panel:
            self.retire_panel(chat_id, panel[0])
            clear_chat_panel(self.database, chat_id)

    def show(self, chat_id, text, rows, *, html_body=None):
        title, separator, body = text.partition("\n")
        formatted = f"<b>{escape(title)}</b>"
        formatted += f"\n\n{html_body}" if html_body is not None else f"{separator}{escape(body)}"
        params = {
            "chat_id": chat_id,
            "text": formatted,
            "parse_mode": "HTML",
            "reply_markup": {"inline_keyboard": rows},
            "link_preview_options": {"is_disabled": True},
        }
        previous = chat_panel(self.database, chat_id)
        if previous and previous[1] == "text":
            try:
                self.call("editMessageText", message_id=previous[0], **params)
                return
            except TelegramError as exc:
                if not any(reason in exc.description for reason in (
                    "message to edit not found", "message can't be edited", "there is no text",
                )):
                    raise
        self.replace_panel(chat_id, previous, "text", "sendMessage", params)

    def load_subjects(self, owner, change=None):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.row_factory = sqlite3.Row
            new_id = change_subjects(db, owner, change) if change else None
            return subjects(db, owner), new_id

    def display_menu(self, chat_id, items, text, rows, *, at_bottom=False):
        menu = chat_menu(self.database, chat_id)
        if not menu:
            legacy = chat_panel(self.database, chat_id)
            if legacy and legacy[1] == "text":
                save_chat_menu(self.database, chat_id, *legacy)
                menu = legacy

        theme = chat_theme(self.database, chat_id)
        photo_key = (theme, tuple((item["name"], item["total"], item["done"]) for item in items))
        params = {
            "chat_id": chat_id,
            "parse_mode": "HTML",
            "reply_markup": {"inline_keyboard": rows},
        }
        menu_missing = False
        if menu and not at_bottom and self.menu_photos.get(chat_id) == (menu[0], photo_key):
            try:
                self.call(
                    "editMessageReplyMarkup", chat_id=chat_id, message_id=menu[0],
                    reply_markup=params["reply_markup"],
                )
                return
            except TelegramError as exc:
                if "message to edit not found" not in exc.description:
                    raise
                menu_missing = True

        try:
            image = render_card(items, theme, image_format="JPEG")
        except (ImportError, OSError):
            image = None

        title, _, body = text.partition("\n")
        formatted = f"<b>{escape(title)}</b>\n{escape(body)}"
        caption = f"<b>{escape(title)}</b>" if items else formatted
        if menu and not at_bottom and not menu_missing:
            message_id, kind = menu
            try:
                if image is not None:
                    self.call(
                        "editMessageMedia", chat_id=chat_id, message_id=message_id,
                        media={"type": "photo", "media": "attach://photo", "caption": caption, "parse_mode": "HTML"},
                        reply_markup=params["reply_markup"], photo=image,
                    )
                    if kind != "photo":
                        save_chat_menu(self.database, chat_id, message_id, "photo")
                    self.menu_photos[chat_id] = (message_id, photo_key)
                    return
                if kind == "photo":
                    self.call("editMessageCaption", message_id=message_id, caption=formatted, **params)
                else:
                    self.call("editMessageText", message_id=message_id, text=formatted, **params)
                self.menu_photos.pop(chat_id, None)
                return
            except TelegramError as exc:
                if not any(reason in exc.description for reason in ("message to edit not found", "message can't be edited")):
                    raise

        result = None
        if image is not None:
            try:
                result = self.call("sendPhoto", caption=caption, photo=image, **params)
            except TelegramError as exc:
                if not exc.description:
                    raise
                LOG.warning("Telegram отклонил картинку нового меню. Показываю текст.")
        if result is None:
            result = self.call("sendMessage", text=formatted, **params)
            kind = "text"
        else:
            kind = "photo"
        message_id = result["message_id"]
        save_chat_menu(self.database, chat_id, message_id, kind)
        if kind == "photo":
            self.menu_photos[chat_id] = (message_id, photo_key)
        else:
            self.menu_photos.pop(chat_id, None)
        try:
            self.call("pinChatMessage", chat_id=chat_id, message_id=message_id, disable_notification=True)
        except TelegramError:
            LOG.warning("Не удалось закрепить главное меню.")
        if menu and not self.delete_message(chat_id, menu[0]):
            self.retire_menu(chat_id, menu[0])

    def retire_menu(self, chat_id, message_id):
        # Older home messages remain in chat history, but only the latest has active buttons.
        for method, params in (
            ("unpinChatMessage", {}),
            ("editMessageReplyMarkup", {"reply_markup": {"inline_keyboard": []}}),
        ):
            try:
                self.call(method, chat_id=chat_id, message_id=message_id, **params)
            except TelegramError:
                pass

    def show_list(self, chat_id, items, page=0, *, at_bottom=False):
        with self.menu_lock:
            with self.menu_updates_lock:
                pending = self.menu_updates.pop(chat_id, None)
                if pending:
                    pending.cancel()
            self.render_list(chat_id, items, page, at_bottom=at_bottom)

    def queue_menu_update(self, chat_id, owner, page, *, delay=MENU_REFRESH_DELAY):
        with self.menu_updates_lock:
            pending = self.menu_updates.get(chat_id)
            if pending:
                pending.cancel()
            timer = Timer(delay, self.flush_menu_update, args=(chat_id, owner, page))
            timer.daemon = True
            self.menu_updates[chat_id] = timer
            timer.start()

    def flush_menu_update(self, chat_id, owner, page):
        with self.menu_lock:
            with self.menu_updates_lock:
                if self.menu_updates.get(chat_id) is not current_thread():
                    return
                self.menu_updates.pop(chat_id)
            try:
                self.render_list(chat_id, self.load_subjects(owner)[0], page)
            except (TelegramError, sqlite3.Error):
                LOG.warning("Не удалось обновить главное меню после нажатия кнопки.")

    def render_list(self, chat_id, items, page=0, *, at_bottom=False):
        items = sorted(items, key=lambda item: item["done"] == item["total"])
        last_page = max(0, (len(items) - 1) // PAGE_SIZE)
        page = min(page, last_page)
        total = sum(item["total"] for item in items)
        done = sum(item["done"] for item in items)
        filled = (10 * done) // total if total else 0
        progress = "▰" * filled + "▱" * (10 - filled)
        text = f"📚 Мои предметы\n\n{progress}   {done} из {total}\nОсталось заданий — {total - done}"
        if not items:
            text = "📚 Мои предметы\nСписок пуст. Добавь первый предмет."
        rows = []
        for item in items[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]:
            name = subject_name(item["name"])
            debt = item["total"] - item["done"]
            status = f"ещё {debt}" if debt else "закрыт" if item["total"] else "0 заданий"
            icon = "◷" if debt else "✓" if item["total"] else "○"
            label = name if len(name) <= 32 else name[:31] + "…"
            rows.append([button(f"{icon}  {label} · {status}", f"card:{item['id']}:{page}")])
        navigation = []
        if page > 0:
            navigation.append(button("‹ Назад", f"list:{page - 1}"))
        if page < last_page:
            navigation.append(button("Дальше ›", f"list:{page + 1}"))
        if navigation:
            rows.append(navigation)
        rows.append([button("＋  Добавить предмет", "add", "primary")])
        rows.append([button("📊 Сводка", "stats"), button("🎨 Тема", "theme")])
        rows.append([button("🔔 Напоминания", "reminders")])
        self.display_menu(chat_id, items, text, rows, at_bottom=at_bottom)

    def return_to_list(self, chat_id, owner, page=0, *, at_bottom=False):
        self.show_list(chat_id, self.load_subjects(owner)[0], page, at_bottom=at_bottom)
        self.close_panel(chat_id)

    def show_themes(self, chat_id, group=None):
        selected = chat_theme(self.database, chat_id) or DEFAULT_THEME
        if group is None:
            rows = [
                [button(f"{label}{'  ✓' if selected in names else ''}", f"theme:group:{key}")]
                for key, (label, names) in THEME_GROUPS.items()
            ]
            rows.append([button("📚 К предметам", "list:0")])
            self.show(chat_id, "🎨 Темы\n\nВыбери группу.", rows)
            return
        label, names = THEME_GROUPS[group]
        rows = [
            [button(f"{THEMES[name].label}{'  ✓' if name == selected else ''}", f"theme:{name}")]
            for name in names
        ]
        rows.append([button("‹ К группам", "theme"), button("📚 К предметам", "list:0")])
        self.show(chat_id, label, rows)

    def show_reminders(self, chat_id):
        selected, _ = reminder_settings(self.database, chat_id)
        status = "Сейчас выключены." if selected is None else f"Включены на {selected}:00 МСК."
        hours = [
            button(f"{hour}:00{' ✓' if hour == selected else ''}", f"reminders:{hour}")
            for hour in REMINDER_HOURS
        ]
        rows = [hours[:2], hours[2:]]
        if selected is not None:
            rows.append([button("Выключить", "reminders:off")])
        rows.append([button("🧪 Проверить сейчас", "reminders:test", "primary")])
        rows.append([button("📚 К предметам", "list:0")])
        self.show(
            chat_id,
            f"🔔 Напоминания\n\n{status}\nВыбери время по Москве. Бот напишет, если есть долг.",
            rows,
        )

    def show_reminder_preview(self, chat_id, owner, variant, scenario="actual"):
        if scenario == "actual":
            items, _ = self.load_subjects(owner)
            debts = [item for item in items if item["done"] < item["total"]]
            if not debts:
                scenario = "low"
        if scenario in REMINDER_EXAMPLES:
            item = REMINDER_EXAMPLES[scenario]
            items = [item]
        else:
            item = min(debts, key=lambda subject: subject["total"] - subject["done"])
        next_variant = (variant + 1) % len(REMINDER_LINES)
        self.show(
            chat_id,
            "🧪 Тест напоминания",
            [[button("Мало долгов", "reminders:test:low:0"), button("Много долгов", "reminders:test:high:0")],
             [button("🔄 Другой текст", f"reminders:test:{scenario}:{next_variant}"),
              button("‹ К настройкам", "reminders")]],
            html_body=reminder_html(item, items, variant),
        )

    def send_due_reminders(self, now):
        day = now.date().isoformat()
        ordinal = now.date().toordinal()
        for chat_id, previous_id in due_reminders(self.database, now.hour, day):
            items, _ = self.load_subjects(chat_id)
            debts = [item for item in items if item["done"] < item["total"]]
            if not debts or not claim_reminder(self.database, chat_id, now.hour, day):
                continue
            item = debts[(ordinal + chat_id) % len(debts)]
            variant = (ordinal + chat_id) % len(REMINDER_LINES)
            rows = [[button("📘 Открыть предмет", f"remind:open:{item['id']}"), button("Позже", "remind:later")]]
            if item["total"] - item["done"] == 1:
                rows.insert(0, [button("✅ Закрыл", f"remind:done:{item['id']}:{item['total']}", "success")])
            try:
                result = self.call(
                    "sendMessage", chat_id=chat_id, text=reminder_html(item, items, variant),
                    parse_mode="HTML", link_preview_options={"is_disabled": True},
                    reply_markup={"inline_keyboard": rows},
                )
            except TelegramError:
                LOG.warning("Не удалось отправить запланированное напоминание.")
                continue
            save_reminder_message(self.database, chat_id, result["message_id"])
            if previous_id:
                self.retire_panel(chat_id, previous_id)

    def reminder_callback(self, chat_id, owner, data):
        _, message_id = reminder_settings(self.database, chat_id)
        parts = data.split(":")
        if parts == ["remind", "later"]:
            self.retire_panel(chat_id, message_id)
            save_reminder_message(self.database, chat_id, None)
            return
        if len(parts) not in (3, 4) or not all(part.isascii() and part.isdecimal() for part in parts[2:]):
            return
        action, item_id = parts[1], int(parts[2])
        if not 0 < item_id <= 2 ** 53 - 1:
            return
        if action == "done" and len(parts) == 4 and 0 < int(parts[3]) <= MAX_TASKS:
            complete_reminded_task(self.database, owner, item_id, int(parts[3]))
        elif action != "open" or len(parts) != 3:
            return
        self.adding.pop(owner, None)
        items, _ = self.load_subjects(owner)
        self.show_list(chat_id, items)
        item = next((entry for entry in items if entry["id"] == item_id), None)
        if item:
            self.show_card(chat_id, item, 0)
        self.retire_panel(chat_id, message_id)
        save_reminder_message(self.database, chat_id, None)

    def show_card(self, chat_id, item, page):
        total, done = item["total"], item["done"]
        debt = total - done
        filled = (10 * done) // total if total else 0
        bar = "▰" * filled + "▱" * (10 - filled)
        status = f"Осталось {debt}" if debt else "✅ Предмет закрыт" if total else "Заданий пока нет"
        text = f"📘 {subject_name(item['name'])}\n\n{bar}\nСделано {done} из {total} · {status}"
        target = f"{item['id']}:{page}"
        rows = [
            [button("− Сделано", f"d-:{target}"), button("+ Сделано", f"d+:{target}", "success")],
            [button("− Всего", f"t-:{target}"), button("+ Всего", f"t+:{target}")],
            [button("‹ К предметам", f"list:{page}"), button("Удалить", f"remove:{target}")],
        ]
        self.show(chat_id, text, rows)

    def prompt_name(self, chat_id, owner):
        self.show(chat_id, "＋ Новый предмет · 1 из 2\n\nОтправь название предмета.", [[button("‹ Отмена", "cancel")]])
        self.adding[owner] = SubjectDraft()

    def show_draft(self, chat_id, draft, error=""):
        rows = []
        for field, label, value in (("t", "Всего", draft.total), ("d", "Сделано", draft.done)):
            rows.append([
                button("−5", f"draft:{field}:-5"),
                button("−1", f"draft:{field}:-1"),
                button(f"{label} {value}", "draft:count"),
                button("+1", f"draft:{field}:+1"),
                button("+5", f"draft:{field}:+5"),
            ])
        if draft.done < draft.total:
            rows.append([button("✓ Всё сделано", "draft:all")])
        rows.append([button("‹ Отмена", "cancel"), button("✓ Сохранить", "draft:save", "success")])
        note = error or "Настрой числа кнопками. Можно также отправить, например, 18 12."
        self.show(
            chat_id,
            f"＋ Новый предмет · 2 из 2\n\n{draft.name}\nОсталось {draft.total - draft.done}\n\n{note}",
            rows,
        )

    def add_input(self, chat_id, owner, text):
        draft = self.adding[owner]
        if not draft.name:
            name = subject_name(text)
            if not 1 <= len(name) <= 80:
                self.show(
                    chat_id, "＋ Новый предмет · 1 из 2\n\nНазвание должно содержать от 1 до 80 символов.",
                    [[button("‹ Отмена", "cancel")]],
                )
                return
            draft.name = name
            self.show_draft(chat_id, draft)
            return

        parts = text.split()
        if not 1 <= len(parts) <= 2 or not all(
            part.isascii() and part.isdecimal() and len(part) <= 5 for part in parts
        ):
            self.show_draft(chat_id, draft, "Введи одно или два целых числа от 0 до 99 999. Например, 18 12.")
            return
        total, done = int(parts[0]), int(parts[1]) if len(parts) == 2 else 0
        if done > total:
            self.show_draft(chat_id, draft, "Сделано не может быть больше общего числа.")
            return
        draft.total, draft.done = total, done
        self.save_draft(chat_id, owner, draft)

    def save_draft(self, chat_id, owner, draft):
        items, new_id = self.load_subjects(owner, {
            "action": "add", "name": draft.name, "total": draft.total, "done": draft.done,
        })
        self.adding.pop(owner)
        item = next(item for item in items if item["id"] == new_id)
        self.show_list(chat_id, items)
        self.show_card(chat_id, item, 0)

    def draft_callback(self, chat_id, owner, parts):
        draft = self.adding.get(owner)
        if not draft or not draft.name or parts == ["count"]:
            return
        if parts == ["save"]:
            self.save_draft(chat_id, owner, draft)
            return
        if parts == ["all"]:
            draft.done = draft.total
        elif len(parts) == 2 and parts[1] in DRAFT_STEPS:
            field, step = parts
            delta = DRAFT_STEPS[step]
            if field == "t":
                draft.total = max(draft.done, min(MAX_TASKS, draft.total + delta))
            elif field == "d":
                draft.done = max(0, min(draft.total, draft.done + delta))
            else:
                return
        else:
            return
        self.show_draft(chat_id, draft)

    def chat_callback(self, data, chat_id, owner):
        parts = data.split(":")
        action = parts[0]
        if data == "add":
            self.prompt_name(chat_id, owner)
            return
        if action == "draft":
            self.draft_callback(chat_id, owner, parts[1:])
            return
        self.adding.pop(owner, None)
        if action == "reminders":
            if parts == ["reminders", "test"]:
                self.show_reminder_preview(chat_id, owner, 0)
                return
            if len(parts) == 3 and parts[1] == "test" and parts[2] in map(str, range(len(REMINDER_LINES))):
                self.show_reminder_preview(chat_id, owner, int(parts[2]))
                return
            if (len(parts) == 4 and parts[1] == "test" and parts[2] in ("actual", "low", "high")
                    and parts[3] in map(str, range(len(REMINDER_LINES)))):
                self.show_reminder_preview(chat_id, owner, int(parts[3]), parts[2])
                return
            if len(parts) == 2:
                choice = parts[1]
                if choice == "off":
                    _, message_id = reminder_settings(self.database, chat_id)
                    save_reminder_hour(self.database, chat_id, None)
                    if message_id:
                        self.retire_panel(chat_id, message_id)
                        save_reminder_message(self.database, chat_id, None)
                elif choice in {str(hour) for hour in REMINDER_HOURS}:
                    save_reminder_hour(self.database, chat_id, int(choice))
                else:
                    return
            self.show_reminders(chat_id)
            return
        if data == "theme":
            self.show_themes(chat_id)
            return
        if action == "theme" and len(parts) == 3 and parts[1] == "group" and parts[2] in THEME_GROUPS:
            self.show_themes(chat_id, parts[2])
            return
        if action == "theme" and len(parts) == 2 and parts[1] in THEMES:
            save_chat_theme(self.database, chat_id, parts[1])
            self.queue_menu_update(chat_id, owner, 0, delay=0)
            self.close_panel(chat_id)
            return
        if data in ("cancel", "stats_image"):
            self.return_to_list(chat_id, owner)
            return
        if action == "list" and len(parts) == 2 and parts[1].isdigit():
            self.return_to_list(chat_id, owner, int(parts[1]))
            return
        if action == "stats" and (len(parts) == 1 or len(parts) == 2 and parts[1].isdigit()):
            self.send_stats(chat_id, owner, int(parts[1]) if len(parts) == 2 else 0)
            return
        if len(parts) != 3 or not all(part.isdigit() for part in parts[1:]):
            return
        item_id, page = map(int, parts[1:])
        if not 0 < item_id <= 2 ** 53 - 1:
            return
        steps = {"t-": ("total", -1), "t+": ("total", 1), "d-": ("done", -1), "d+": ("done", 1)}
        change = None
        if action in steps:
            field, amount = steps[action]
            change = {"action": "step", "id": item_id, "field": field, "amount": amount}
        elif action == "delete":
            change = {"action": "delete", "id": item_id}
        elif action not in ("card", "remove"):
            return
        items, _ = self.load_subjects(owner, change)
        item = next((item for item in items if item["id"] == item_id), None)
        if item is None:
            self.show_list(chat_id, items, page)
            self.close_panel(chat_id)
        elif action == "remove":
            self.show(chat_id, f"Удалить предмет «{subject_name(item['name'])}»?", [[
                button("‹ Назад", f"card:{item_id}:{page}"),
                button("Да, удалить", f"delete:{item_id}:{page}", "danger"),
            ]])
        else:
            try:
                self.show_card(chat_id, item, page)
            finally:
                if change:
                    self.queue_menu_update(chat_id, owner, page)

    def send_stats(self, chat_id, user_id, page=0):
        try:
            items, _ = self.load_subjects(user_id)
            messages = stats_pages(items)
        except sqlite3.Error:
            LOG.exception("Не удалось прочитать статистику")
            messages = ["Не удалось загрузить статистику. Попробуй ещё раз."]
        page = min(page, len(messages) - 1)
        navigation = []
        if page:
            navigation.append(button("‹ Назад", f"stats:{page - 1}"))
        if page + 1 < len(messages):
            navigation.append(button("Дальше ›", f"stats:{page + 1}"))
        rows = [navigation] if navigation else []
        rows.append([button("📚 К предметам", "list:0")])
        counter = f" · {page + 1}/{len(messages)}" if len(messages) > 1 else ""
        self.show(chat_id, f"📊 Сводка по предметам{counter}", rows, html_body=messages[page])

    def handle(self, update):
        if "callback_query" in update:
            query = update["callback_query"]
            message = query.get("message", {})
            chat = message.get("chat", {})
            if chat.get("type") != "private":
                return
            data = query.get("data", "")
            owner = query["from"]["id"]
            if data.startswith("remind:"):
                hour, reminder_id = reminder_settings(self.database, chat["id"])
                if hour is not None and message["message_id"] == reminder_id:
                    self.callback_answers.submit(self.acknowledge, query["id"])
                    self.reminder_callback(chat["id"], owner, data)
                else:
                    self.call("answerCallbackQuery", callback_query_id=query["id"], text="Это напоминание уже неактуально.")
                return
            menu = chat_menu(self.database, chat["id"])
            panel = chat_panel(self.database, chat["id"])
            if not any(screen and message["message_id"] == screen[0] for screen in (menu, panel)):
                self.call("answerCallbackQuery", callback_query_id=query["id"], text="Открой актуальное меню командой /start.")
                return
            self.callback_answers.submit(self.acknowledge, query["id"])
            if not menu:
                self.show_list(chat["id"], self.load_subjects(owner)[0])
            self.chat_callback(data, chat["id"], owner)
            return

        message = update.get("message", {})
        chat = message.get("chat", {})
        if chat.get("type") != "private":
            return
        text = message.get("text", "")
        words = text.split(maxsplit=1)
        if not words:
            return
        command = words[0].partition("@")[0]
        chat_id, owner = chat["id"], message["from"]["id"]
        if command == "/start":
            self.adding.pop(owner, None)
            self.return_to_list(chat_id, owner, at_bottom=True)
            return
        if command in ("/subjects", "/cancel", "/card"):
            self.adding.pop(owner, None)
            self.return_to_list(chat_id, owner)
        elif command == "/add":
            if not chat_menu(self.database, chat_id):
                self.show_list(chat_id, self.load_subjects(owner)[0])
            self.prompt_name(chat_id, owner)
        elif command in ("/stats", "/theme", "/reminders"):
            self.adding.pop(owner, None)
            if not chat_menu(self.database, chat_id):
                self.show_list(chat_id, self.load_subjects(owner)[0])
            if command == "/theme":
                self.show_themes(chat_id)
            elif command == "/reminders":
                self.show_reminders(chat_id)
            else:
                self.send_stats(chat_id, owner)
        elif not command.startswith("/") and owner in self.adding:
            self.add_input(chat_id, owner, text)
        else:
            return
        self.delete_message(chat_id, message["message_id"])

    def run(self):
        while True:
            try:
                self.setup()
                print("Бот подключён к Telegram.", flush=True)
                break
            except TelegramError as exc:
                LOG.warning("Не удалось настроить бота (%s). Повтор через 10 секунд.", exc)
                time.sleep(10)

        offset = 0
        last_check = None
        while True:
            now = datetime.now(MOSCOW)
            check_minute = now.replace(second=0, microsecond=0)
            if check_minute != last_check:
                try:
                    self.send_due_reminders(now)
                except sqlite3.Error:
                    LOG.exception("Не удалось проверить расписание напоминаний.")
                last_check = check_minute
            try:
                updates = self.call(
                    "getUpdates", offset=offset, timeout=25,
                    allowed_updates=["message", "callback_query"],
                )
            except TelegramError as exc:
                if exc.status == 409:
                    if "webhook" in exc.description:
                        LOG.error("Telegram отклонил получение обновлений: для бота включён вебхук.")
                    else:
                        LOG.error("Telegram отклонил получение обновлений: тот же токен уже используется другим процессом. Остановите лишний экземпляр и запустите бота снова.")
                    return
                status = f" (HTTP {exc.status})" if exc.status else ""
                LOG.warning("Не удалось получить обновления Telegram%s. Повтор через 5 секунд.", status)
                time.sleep(5)
                continue
            for update in updates:
                try:
                    self.handle(update)
                except TelegramError as exc:
                    LOG.warning("Не удалось ответить в Telegram (%s).", exc)
                except sqlite3.Error:
                    LOG.exception("Не удалось обработать изменение предмета")
                offset = update["update_id"] + 1
