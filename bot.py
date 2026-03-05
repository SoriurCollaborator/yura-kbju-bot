#!/usr/bin/env python3
"""
Telegram bot for KBJU (P/F/C) calorie tracking.

Input format examples:
  б30 ж15 у10 омлет
  б5 у25
Calories are computed: K = B*4 + Ж*9 + У*4

Commands:
  /target <kcal>  - set daily calorie target
  /day            - show entries for today
  /history        - show result/target for last 30 days (runtime-only)

Data is stored in-memory only (lost on restart).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, date, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from dotenv import load_dotenv
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ---------- Parsing ----------

TOKEN_RE = re.compile(r"(?i)(?:^|\s)([бb]|ж|у)\s*([0-9]{1,4})(?=\s|$)")

def parse_kbju(text: str) -> Tuple[Optional[int], Optional[int], Optional[int], str]:
    """
    Returns (protein, fat, carbs, comment).
    Supports Cyrillic letters:
      б / B - protein
      ж     - fat
      у     - carbs
    """
    if not text:
        return None, None, None, ""

    p = f = c = None
    # Find all tokens
    matches = list(TOKEN_RE.finditer(text))
    if not matches:
        return None, None, None, text.strip()

    # Collect values; last occurrence wins
    for m in matches:
        key = m.group(1).lower()
        val = int(m.group(2))
        if key in ("б", "b"):
            p = val
        elif key == "ж":
            f = val
        elif key == "у":
            c = val

    # Remove matched tokens from comment
    comment = text
    for m in reversed(matches):
        comment = comment[: m.start()] + comment[m.end() :]
    comment = " ".join(comment.strip().split())
    return p, f, c, comment

def kcal(protein: int, fat: int, carbs: int) -> int:
    return protein * 4 + fat * 9 + carbs * 4


# ---------- Data model (runtime only) ----------

@dataclass
class Entry:
    ts_utc: datetime
    day: date
    protein: int
    fat: int
    carbs: int
    calories: int
    comment: str = ""

@dataclass
class UserData:
    target_kcal: Optional[int] = None
    entries: List[Entry] = field(default_factory=list)

USERS: Dict[int, UserData] = {}


def user_data(user_id: int) -> UserData:
    if user_id not in USERS:
        USERS[user_id] = UserData()
    return USERS[user_id]


def today_local(tz: timezone) -> date:
    return datetime.now(tz=tz).date()


def format_day_summary(ud: UserData, day: date, target: Optional[int]) -> str:
    day_entries = [e for e in ud.entries if e.day == day]
    total_kcal = sum(e.calories for e in day_entries)
    if target:
        return f"{total_kcal}/{target}"
    return f"{total_kcal}/(target not set)"


def aggregate_last_n_days(ud: UserData, tz: timezone, n: int = 30) -> List[Tuple[date, int]]:
    # Aggregate calories per day
    totals: Dict[date, int] = {}
    for e in ud.entries:
        totals[e.day] = totals.get(e.day, 0) + e.calories

    # Create list for last n days including days without entries
    end = today_local(tz)
    days = [end - timedelta(days=i) for i in range(n)]
    out: List[Tuple[date, int]] = []
    for d in reversed(days):  # oldest -> newest
        out.append((d, totals.get(d, 0)))
    return out


# ---------- Handlers ----------

HELP_TEXT = (
    "🍽️ *KBЖУ калории бот*\n\n"
    "Вводи сообщения так:\n"
    "• `б30 ж15 у10 омлет`\n"
    "• `б5 у25`\n"
    "Ккал считаются автоматически: `Б×4 + Ж×9 + У×4`.\n\n"
    "*Команды:*\n"
    "• `/target 1800` — установить цель ккал в день\n"
    "• `/target` — показать текущую цель\n"
    "• `/day` — показать записи за сегодня\n"
    "• `/history` — последние 30 дней в формате `result/target`\n\n"
    "_Данные хранятся только в памяти (после перезапуска всё сбросится)._"
)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(HELP_TEXT, parse_mode=ParseMode.MARKDOWN)


async def target_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    ud = user_data(uid)

    if not context.args:
        if ud.target_kcal is None:
            await update.message.reply_text("Цель не установлена. Пример: `/target 1800`", parse_mode=ParseMode.MARKDOWN)
        else:
            await update.message.reply_text(f"Текущая цель: *{ud.target_kcal}* ккал/день", parse_mode=ParseMode.MARKDOWN)
        return

    try:
        target = int(context.args[0])
        if target <= 0 or target > 20000:
            raise ValueError
    except ValueError:
        await update.message.reply_text("Нужно число ккал. Пример: `/target 1800`", parse_mode=ParseMode.MARKDOWN)
        return

    ud.target_kcal = target
    await update.message.reply_text(f"✅ Установил цель: *{target}* ккал/день", parse_mode=ParseMode.MARKDOWN)


async def day_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    ud = user_data(uid)

    tz = timezone.utc  # Telegram doesn't provide user tz; keep consistent
    d = today_local(tz)
    entries = [e for e in ud.entries if e.day == d]

    if not entries:
        await update.message.reply_text("За сегодня записей нет.")
        return

    total_p = sum(e.protein for e in entries)
    total_f = sum(e.fat for e in entries)
    total_c = sum(e.carbs for e in entries)
    total_k = sum(e.calories for e in entries)
    target = ud.target_kcal

    lines = []
    for i, e in enumerate(entries, start=1):
        comment = f" — {e.comment}" if e.comment else ""
        lines.append(f"{i}. Б{e.protein} Ж{e.fat} У{e.carbs} = *{e.calories}* ккал{comment}")

    header = f"📅 *{d.isoformat()}*\n"
    totals = f"\n\nИтого: Б{total_p} Ж{total_f} У{total_c} = *{total_k}* ккал"
    if target:
        totals += f"\nЦель: *{target}* ккал → *{total_k}/{target}*"
    else:
        totals += "\nЦель не установлена → `/target 1800`"

    await update.message.reply_text(header + "\n".join(lines) + totals, parse_mode=ParseMode.MARKDOWN)


async def history_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    ud = user_data(uid)
    tz = timezone.utc
    target = ud.target_kcal

    rows = aggregate_last_n_days(ud, tz, n=30)
    # Build output
    lines = ["🗓️ *Последние 30 дней* (старые → новые):"]
    for d, total in rows:
        if target:
            lines.append(f"`{d.isoformat()}` — *{total}/{target}*")
        else:
            lines.append(f"`{d.isoformat()}` — *{total}/(target not set)*")
    if target is None:
        lines.append("\nУстанови цель: `/target 1800`")

    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.text:
        return

    text = update.message.text.strip()

    # Ignore commands handled elsewhere
    if text.startswith("/"):
        return

    p, f, c, comment = parse_kbju(text)
    if p is None and f is None and c is None:
        # Not a KBJU line — show help hint
        await update.message.reply_text("Не понял запись. Пример: `б30 ж15 у10 омлет`", parse_mode=ParseMode.MARKDOWN)
        return

    # Default missing macros to 0
    protein = int(p or 0)
    fat = int(f or 0)
    carbs = int(c or 0)
    calories = kcal(protein, fat, carbs)

    uid = update.effective_user.id
    ud = user_data(uid)

    tz = timezone.utc
    now = datetime.now(tz=timezone.utc)
    d = today_local(tz)

    ud.entries.append(Entry(
        ts_utc=now,
        day=d,
        protein=protein,
        fat=fat,
        carbs=carbs,
        calories=calories,
        comment=comment,
    ))

    # Reply with confirmation + today's progress
    target = ud.target_kcal
    summary = format_day_summary(ud, d, target)
    comment_part = f"\nКомментарий: _{comment}_" if comment else ""
    await update.message.reply_text(
        f"✅ Добавил: Б{protein} Ж{fat} У{carbs} = *{calories}* ккал{comment_part}\nСегодня: *{summary}*",
        parse_mode=ParseMode.MARKDOWN
    )


def build_app() -> Application:
    load_dotenv()
    token = os.getenv("TG_BOT_API_KEY")
    if not token:
        raise RuntimeError("Missing TG_BOT_API_KEY in environment/.env")

    app = Application.builder().token(token).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", start))
    app.add_handler(CommandHandler("target", target_cmd))
    app.add_handler(CommandHandler("day", day_cmd))
    app.add_handler(CommandHandler("history", history_cmd))

    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    return app


def main() -> None:
    app = build_app()
    print("Bot is running (long polling)...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
