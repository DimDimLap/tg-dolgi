import asyncio
import logging
import sqlite3
from weakref import WeakValueDictionary
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html import escape
from itertools import groupby

from aiogram import Bot as TelegramBot, Dispatcher, F
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter, TelegramServerError
from aiogram.types import BufferedInputFile, CallbackQuery, InputMediaPhoto, Message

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


class Bot:
    def __init__(self, token, database):
        self.telegram = TelegramBot(token)
        self.database = database
        self.adding = {}
        self.chat_locks = WeakValueDictionary()
        self.menu_locks = WeakValueDictionary()
        self.render_lock = asyncio.Lock()
        self.menu_updates = {}
        self.menu_photos = {}
        self.tasks = set()

    def background(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    async def acknowledge(self, query_id):
        try:
            await self.telegram.answer_callback_query(callback_query_id=query_id)
        except TelegramAPIError:
            LOG.debug("Не удалось подтвердить нажатие кнопки.")

    async def edit(self, method, **params):
        try:
            return await method(**params)
        except TelegramBadRequest as exc:
            if "message is not modified" not in exc.message.lower():
                raise

    async def setup(self):
        commands = [
            {"command": "start", "description": "Открыть счётчик долгов"},
            {"command": "stats", "description": "Показать остаток по предметам"},
            {"command": "theme", "description": "Выбрать тему картинки меню"},
            {"command": "reminders", "description": "Настроить напоминания о долгах"},
            {"command": "subjects", "description": "Открыть список предметов"},
            {"command": "add", "description": "Добавить предмет"},
            {"command": "cancel", "description": "Отменить добавление"},
        ]
        await self.telegram.set_my_commands(commands=commands)
        await self.telegram.set_chat_menu_button(menu_button={"type": "commands"})

    async def delete_message(self, chat_id, message_id):
        try:
            await self.telegram.delete_message(chat_id=chat_id, message_id=message_id)
        except TelegramAPIError:
            return False
        return True

    async def replace_panel(self, chat_id, previous, kind, method, params):
        result = await method(**params)
        save_chat_panel(self.database, chat_id, result.message_id, kind)
        if previous:
            await self.retire_panel(chat_id, previous[0])

    async def retire_panel(self, chat_id, message_id):
        menu = chat_menu(self.database, chat_id)
        if menu and menu[0] == message_id:
            return
        if not await self.delete_message(chat_id, message_id):
            try:
                await self.edit(
                    self.telegram.edit_message_reply_markup, chat_id=chat_id, message_id=message_id,
                    reply_markup={"inline_keyboard": []},
                )
            except TelegramAPIError:
                LOG.warning("Не удалось убрать кнопки со старого экрана.")

    async def close_panel(self, chat_id):
        panel = chat_panel(self.database, chat_id)
        if panel:
            await self.retire_panel(chat_id, panel[0])
            clear_chat_panel(self.database, chat_id)

    async def show(self, chat_id, text, rows, *, html_body=None):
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
                await self.edit(self.telegram.edit_message_text, message_id=previous[0], **params)
                return
            except TelegramAPIError as exc:
                if not any(reason in exc.message.lower() for reason in (
                    "message to edit not found", "message can't be edited", "there is no text",
                )):
                    raise
        await self.replace_panel(chat_id, previous, "text", self.telegram.send_message, params)

    def load_subjects(self, owner, change=None):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.row_factory = sqlite3.Row
            new_id = change_subjects(db, owner, change) if change else None
            return subjects(db, owner), new_id

    async def display_menu(self, chat_id, items, text, rows, *, at_bottom=False):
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
                await self.edit(
                    self.telegram.edit_message_reply_markup, chat_id=chat_id, message_id=menu[0],
                    reply_markup=params["reply_markup"],
                )
                return
            except TelegramAPIError as exc:
                if "message to edit not found" not in exc.message.lower():
                    raise
                menu_missing = True

        try:
            async with self.render_lock:
                image = await asyncio.to_thread(render_card, items, theme, image_format="JPEG")
        except (ImportError, OSError):
            image = None

        title, _, body = text.partition("\n")
        formatted = f"<b>{escape(title)}</b>\n{escape(body)}"
        caption = f"<b>{escape(title)}</b>" if items else formatted
        if menu and not at_bottom and not menu_missing:
            message_id, kind = menu
            try:
                if image is not None:
                    await self.edit(
                        self.telegram.edit_message_media, chat_id=chat_id, message_id=message_id,
                        media=InputMediaPhoto(
                            media=BufferedInputFile(image, "stats.jpg"), caption=caption, parse_mode="HTML",
                        ),
                        reply_markup=params["reply_markup"],
                    )
                    if kind != "photo":
                        save_chat_menu(self.database, chat_id, message_id, "photo")
                    self.menu_photos[chat_id] = (message_id, photo_key)
                    return
                if kind == "photo":
                    await self.edit(self.telegram.edit_message_caption, message_id=message_id, caption=formatted, **params)
                else:
                    await self.edit(self.telegram.edit_message_text, message_id=message_id, text=formatted, **params)
                self.menu_photos.pop(chat_id, None)
                return
            except TelegramAPIError as exc:
                if not any(reason in exc.message.lower() for reason in ("message to edit not found", "message can't be edited")):
                    raise

        result = None
        if image is not None:
            try:
                result = await self.telegram.send_photo(caption=caption, photo=BufferedInputFile(image, "stats.jpg"), **params)
            except TelegramBadRequest:
                LOG.warning("Telegram отклонил картинку нового меню. Показываю текст.")
        if result is None:
            result = await self.telegram.send_message(text=formatted, **params)
            kind = "text"
        else:
            kind = "photo"
        message_id = result.message_id
        save_chat_menu(self.database, chat_id, message_id, kind)
        if kind == "photo":
            self.menu_photos[chat_id] = (message_id, photo_key)
        else:
            self.menu_photos.pop(chat_id, None)
        try:
            await self.telegram.pin_chat_message(chat_id=chat_id, message_id=message_id, disable_notification=True)
        except TelegramAPIError:
            LOG.warning("Не удалось закрепить главное меню.")
        if menu and not await self.delete_message(chat_id, menu[0]):
            await self.retire_menu(chat_id, menu[0])

    async def retire_menu(self, chat_id, message_id):
        # Older home messages remain in chat history, but only the latest has active buttons.
        for method, params in (
            (self.telegram.unpin_chat_message, {}),
            (self.telegram.edit_message_reply_markup, {"reply_markup": {"inline_keyboard": []}}),
        ):
            try:
                await self.edit(method, chat_id=chat_id, message_id=message_id, **params)
            except TelegramAPIError:
                pass

    async def show_list(self, chat_id, items, page=0, *, at_bottom=False):
        async with self.menu_locks.setdefault(chat_id, asyncio.Lock()):
            pending = self.menu_updates.pop(chat_id, None)
            if pending:
                pending.cancel()
            await self.render_list(chat_id, items, page, at_bottom=at_bottom)

    def queue_menu_update(self, chat_id, owner, page, *, delay=MENU_REFRESH_DELAY):
        pending = self.menu_updates.get(chat_id)
        if pending:
            pending.cancel()
        self.menu_updates[chat_id] = self.background(
            self.flush_menu_update(chat_id, owner, page, delay)
        )

    async def flush_menu_update(self, chat_id, owner, page, delay):
        await asyncio.sleep(delay)
        async with self.menu_locks.setdefault(chat_id, asyncio.Lock()):
            if self.menu_updates.get(chat_id) is not asyncio.current_task():
                return
            self.menu_updates.pop(chat_id)
            try:
                await self.render_list(chat_id, self.load_subjects(owner)[0], page)
            except (TelegramAPIError, sqlite3.Error):
                LOG.warning("Не удалось обновить главное меню после нажатия кнопки.")

    async def render_list(self, chat_id, items, page=0, *, at_bottom=False):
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
        await self.display_menu(chat_id, items, text, rows, at_bottom=at_bottom)

    async def return_to_list(self, chat_id, owner, page=0, *, at_bottom=False):
        await self.show_list(chat_id, self.load_subjects(owner)[0], page, at_bottom=at_bottom)
        await self.close_panel(chat_id)

    async def show_themes(self, chat_id, group=None):
        selected = chat_theme(self.database, chat_id) or DEFAULT_THEME
        if group is None:
            rows = [
                [button(f"{label}{'  ✓' if selected in names else ''}", f"theme:group:{key}")]
                for key, (label, names) in THEME_GROUPS.items()
            ]
            rows.append([button("📚 К предметам", "list:0")])
            await self.show(chat_id, "🎨 Темы\n\nВыбери группу.", rows)
            return
        label, names = THEME_GROUPS[group]
        rows = [
            [button(f"{THEMES[name].label}{'  ✓' if name == selected else ''}", f"theme:{name}")]
            for name in names
        ]
        rows.append([button("‹ К группам", "theme"), button("📚 К предметам", "list:0")])
        await self.show(chat_id, label, rows)

    async def show_reminders(self, chat_id):
        selected, _ = reminder_settings(self.database, chat_id)
        status = "Сейчас выключены." if selected is None else f"Включены на {selected}:00 МСК."
        hours = [
            button(f"{hour}:00{' ✓' if hour == selected else ''}", f"reminders:{hour}")
            for hour in REMINDER_HOURS
        ]
        rows = [hours[:2], hours[2:]]
        if selected is not None:
            rows.append([button("Выключить", "reminders:off")])
        rows.append([button("📚 К предметам", "list:0")])
        await self.show(
            chat_id,
            f"🔔 Напоминания\n\n{status}\nВыбери время по Москве. Бот напишет, если есть долг.",
            rows,
        )

    async def send_due_reminders(self, now):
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
                result = await self.telegram.send_message(
                    chat_id=chat_id, text=reminder_html(item, items, variant),
                    parse_mode="HTML", link_preview_options={"is_disabled": True},
                    reply_markup={"inline_keyboard": rows},
                )
            except TelegramAPIError:
                LOG.warning("Не удалось отправить запланированное напоминание.")
                continue
            save_reminder_message(self.database, chat_id, result.message_id)
            if previous_id:
                await self.retire_panel(chat_id, previous_id)

    async def reminder_callback(self, chat_id, owner, data):
        _, message_id = reminder_settings(self.database, chat_id)
        parts = data.split(":")
        if parts == ["remind", "later"]:
            await self.retire_panel(chat_id, message_id)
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
        await self.show_list(chat_id, items)
        item = next((entry for entry in items if entry["id"] == item_id), None)
        if item:
            await self.show_card(chat_id, item, 0)
        await self.retire_panel(chat_id, message_id)
        save_reminder_message(self.database, chat_id, None)

    async def show_card(self, chat_id, item, page):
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
        await self.show(chat_id, text, rows)

    async def prompt_name(self, chat_id, owner):
        await self.show(chat_id, "＋ Новый предмет · 1 из 2\n\nОтправь название предмета.", [[button("‹ Отмена", "cancel")]])
        self.adding[owner] = SubjectDraft()

    async def show_draft(self, chat_id, draft, error=""):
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
        await self.show(
            chat_id,
            f"＋ Новый предмет · 2 из 2\n\n{draft.name}\nОсталось {draft.total - draft.done}\n\n{note}",
            rows,
        )

    async def add_input(self, chat_id, owner, text):
        draft = self.adding[owner]
        if not draft.name:
            name = subject_name(text)
            if not 1 <= len(name) <= 80:
                await self.show(
                    chat_id, "＋ Новый предмет · 1 из 2\n\nНазвание должно содержать от 1 до 80 символов.",
                    [[button("‹ Отмена", "cancel")]],
                )
                return
            draft.name = name
            await self.show_draft(chat_id, draft)
            return

        parts = text.split()
        if not 1 <= len(parts) <= 2 or not all(
            part.isascii() and part.isdecimal() and len(part) <= 5 for part in parts
        ):
            await self.show_draft(chat_id, draft, "Введи одно или два целых числа от 0 до 99 999. Например, 18 12.")
            return
        total, done = int(parts[0]), int(parts[1]) if len(parts) == 2 else 0
        if done > total:
            await self.show_draft(chat_id, draft, "Сделано не может быть больше общего числа.")
            return
        draft.total, draft.done = total, done
        await self.save_draft(chat_id, owner, draft)

    async def save_draft(self, chat_id, owner, draft):
        items, new_id = self.load_subjects(owner, {
            "action": "add", "name": draft.name, "total": draft.total, "done": draft.done,
        })
        self.adding.pop(owner)
        item = next(item for item in items if item["id"] == new_id)
        await self.show_list(chat_id, items)
        await self.show_card(chat_id, item, 0)

    async def draft_callback(self, chat_id, owner, parts):
        draft = self.adding.get(owner)
        if not draft or not draft.name or parts == ["count"]:
            return
        if parts == ["save"]:
            await self.save_draft(chat_id, owner, draft)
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
        await self.show_draft(chat_id, draft)

    async def chat_callback(self, data, chat_id, owner):
        parts = data.split(":")
        action = parts[0]
        if data == "add":
            await self.prompt_name(chat_id, owner)
            return
        if action == "draft":
            await self.draft_callback(chat_id, owner, parts[1:])
            return
        self.adding.pop(owner, None)
        if action == "reminders":
            if len(parts) >= 2 and parts[1] == "test":
                await self.show_reminders(chat_id)
                return
            if len(parts) == 2:
                choice = parts[1]
                if choice == "off":
                    _, message_id = reminder_settings(self.database, chat_id)
                    save_reminder_hour(self.database, chat_id, None)
                    if message_id:
                        await self.retire_panel(chat_id, message_id)
                        save_reminder_message(self.database, chat_id, None)
                elif choice in {str(hour) for hour in REMINDER_HOURS}:
                    save_reminder_hour(self.database, chat_id, int(choice))
                else:
                    return
            await self.show_reminders(chat_id)
            return
        if data == "theme":
            await self.show_themes(chat_id)
            return
        if action == "theme" and len(parts) == 3 and parts[1] == "group" and parts[2] in THEME_GROUPS:
            await self.show_themes(chat_id, parts[2])
            return
        if action == "theme" and len(parts) == 2 and parts[1] in THEMES:
            save_chat_theme(self.database, chat_id, parts[1])
            self.queue_menu_update(chat_id, owner, 0, delay=0)
            await self.close_panel(chat_id)
            return
        if data in ("cancel", "stats_image"):
            await self.return_to_list(chat_id, owner)
            return
        if action == "list" and len(parts) == 2 and parts[1].isdigit():
            await self.return_to_list(chat_id, owner, int(parts[1]))
            return
        if action == "stats" and (len(parts) == 1 or len(parts) == 2 and parts[1].isdigit()):
            await self.send_stats(chat_id, owner, int(parts[1]) if len(parts) == 2 else 0)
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
            await self.show_list(chat_id, items, page)
            await self.close_panel(chat_id)
        elif action == "remove":
            await self.show(chat_id, f"Удалить предмет «{subject_name(item['name'])}»?", [[
                button("‹ Назад", f"card:{item_id}:{page}"),
                button("Да, удалить", f"delete:{item_id}:{page}", "danger"),
            ]])
        else:
            try:
                await self.show_card(chat_id, item, page)
            finally:
                if change:
                    self.queue_menu_update(chat_id, owner, page)

    async def send_stats(self, chat_id, user_id, page=0):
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
        await self.show(chat_id, f"📊 Сводка по предметам{counter}", rows, html_body=messages[page])

    async def handle_callback(self, query: CallbackQuery):
        message = query.message
        if not message or message.chat.type != "private":
            return
        chat_id = message.chat.id
        data = query.data or ""
        owner = query.from_user.id
        if data.startswith("remind:"):
            hour, reminder_id = reminder_settings(self.database, chat_id)
            if hour is not None and message.message_id == reminder_id:
                self.background(self.acknowledge(query.id))
                await self.reminder_callback(chat_id, owner, data)
            else:
                await self.telegram.answer_callback_query(callback_query_id=query.id, text="Это напоминание уже неактуально.")
            return
        menu = chat_menu(self.database, chat_id)
        panel = chat_panel(self.database, chat_id)
        if not any(screen and message.message_id == screen[0] for screen in (menu, panel)):
            await self.telegram.answer_callback_query(callback_query_id=query.id, text="Открой актуальное меню командой /start.")
            return
        self.background(self.acknowledge(query.id))
        if not menu:
            await self.show_list(chat_id, self.load_subjects(owner)[0])
        await self.chat_callback(data, chat_id, owner)

    async def handle_message(self, message: Message):
        if not message.from_user:
            return
        text = message.text or ""
        words = text.split(maxsplit=1)
        if not words:
            return
        command = words[0].partition("@")[0]
        chat_id, owner = message.chat.id, message.from_user.id
        if command == "/start":
            self.adding.pop(owner, None)
            await self.return_to_list(chat_id, owner, at_bottom=True)
            return
        if command in ("/subjects", "/cancel", "/card"):
            self.adding.pop(owner, None)
            await self.return_to_list(chat_id, owner)
        elif command == "/add":
            if not chat_menu(self.database, chat_id):
                await self.show_list(chat_id, self.load_subjects(owner)[0])
            await self.prompt_name(chat_id, owner)
        elif command in ("/stats", "/theme", "/reminders"):
            self.adding.pop(owner, None)
            if not chat_menu(self.database, chat_id):
                await self.show_list(chat_id, self.load_subjects(owner)[0])
            if command == "/theme":
                await self.show_themes(chat_id)
            elif command == "/reminders":
                await self.show_reminders(chat_id)
            else:
                await self.send_stats(chat_id, owner)
        elif not command.startswith("/") and owner in self.adding:
            await self.add_input(chat_id, owner, text)
        else:
            return
        self.background(self.delete_message(chat_id, message.message_id))

    async def reminder_loop(self):
        while True:
            now = datetime.now(MOSCOW)
            try:
                await self.send_due_reminders(now)
            except sqlite3.Error:
                LOG.exception("Не удалось проверить расписание напоминаний.")
            await asyncio.sleep(max(0, 60 - now.second - now.microsecond / 1_000_000))

    async def log_dispatch_error(self, event):
        LOG.error("Не удалось обработать обновление Telegram.", exc_info=event.exception)
        return True

    async def ordered(self, handler, event, data):
        # Serialize input within a chat, without blocking other users on uploads.
        message = event.message if isinstance(event, CallbackQuery) else event
        if message is None:
            return
        async with self.chat_locks.setdefault(message.chat.id, asyncio.Lock()):
            return await handler(event, data)

    async def configure_menu(self):
        try:
            await self.setup()
        except TelegramAPIError as exc:
            LOG.warning("Menu setup skipped (%s). Polling continues.", type(exc).__name__)

    async def run(self):
        dispatcher = Dispatcher(disable_fsm=True)
        dispatcher.message.middleware(self.ordered)
        dispatcher.callback_query.middleware(self.ordered)
        dispatcher.message.register(self.handle_message, F.chat.type == "private")
        dispatcher.callback_query.register(self.handle_callback)
        dispatcher.errors.register(self.log_dispatch_error)
        async with self.telegram.context():
            while True:
                try:
                    await self.telegram.me()
                    print("Бот подключён к Telegram.", flush=True)
                    break
                except (TelegramNetworkError, TelegramServerError, TelegramRetryAfter) as exc:
                    delay = getattr(exc, "retry_after", 5)
                    LOG.warning("Telegram %s, retry in %s s", type(exc).__name__, delay)
                    await asyncio.sleep(delay)
            self.background(self.configure_menu())
            self.background(self.reminder_loop())
            try:
                await dispatcher.start_polling(
                    self.telegram, polling_timeout=25, handle_as_tasks=True, tasks_concurrency_limit=8, close_bot_session=False,
                )
            finally:
                tasks = list(self.tasks)
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
