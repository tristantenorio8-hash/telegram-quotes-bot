import os
import sqlite3
import logging
import pytz
from datetime import datetime
from dotenv import load_dotenv
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes
from apscheduler.schedulers.asyncio import AsyncIOScheduler

load_dotenv()

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(message)s",
    level=logging.INFO,
)

BOT_TOKEN = os.getenv("BOT_TOKEN")
GROUP_CHAT_ID = os.getenv("GROUP_CHAT_ID")
ADMIN_USER_ID = int(os.getenv("ADMIN_USER_ID"))
TIMEZONE = pytz.timezone(os.getenv("TIMEZONE", "Europe/London"))

DB = "quotes.db"


def init_db():
    with sqlite3.connect(DB) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS quotes (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                text          TEXT NOT NULL,
                scheduled_utc TEXT NOT NULL,
                posted        INTEGER DEFAULT 0,
                created_at    TEXT DEFAULT (datetime('now'))
            )
        """)


def db():
    return sqlite3.connect(DB)


def is_admin(update: Update) -> bool:
    return update.effective_user.id == ADMIN_USER_ID


# ── Commands ──────────────────────────────────────────────────────────────────

async def cmd_chatid(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    await update.message.reply_text(f"Chat ID: `{chat.id}`", parse_mode="Markdown")


async def cmd_start(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Quote Scheduler Bot\n\n"
        "/add DD/MM/YYYY HH:MM Your quote text\n"
        "/list — see pending quotes\n"
        "/delete <id> — remove a quote\n"
        "/help — show this message"
    )


async def cmd_help(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
    await cmd_start(update, _ctx)


async def cmd_add(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return

    usage = "Format: /add DD/MM/YYYY HH:MM Your quote text\nExample: /add 25/12/2026 09:00 Merry Christmas everyone!"

    if len(ctx.args) < 3:
        await update.message.reply_text(usage)
        return

    try:
        date_str, time_str = ctx.args[0], ctx.args[1]
        quote_text = " ".join(ctx.args[2:])
        local_dt = TIMEZONE.localize(
            datetime.strptime(f"{date_str} {time_str}", "%d/%m/%Y %H:%M")
        )
        utc_dt = local_dt.astimezone(pytz.utc)
    except ValueError:
        await update.message.reply_text(f"Couldn't parse that date/time.\n{usage}")
        return

    if utc_dt <= datetime.now(pytz.utc):
        await update.message.reply_text("That date and time is already in the past.")
        return

    with db() as conn:
        cur = conn.execute(
            "INSERT INTO quotes (text, scheduled_utc) VALUES (?, ?)",
            (quote_text, utc_dt.isoformat()),
        )
        quote_id = cur.lastrowid

    await update.message.reply_text(
        f"Scheduled! (id {quote_id})\n"
        f"Posts on {local_dt.strftime('%d %b %Y at %H:%M')} ({TIMEZONE.zone})\n\n"
        f"“{quote_text}”"
    )


async def cmd_list(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return

    with db() as conn:
        rows = conn.execute(
            "SELECT id, text, scheduled_utc FROM quotes WHERE posted=0 ORDER BY scheduled_utc"
        ).fetchall()

    if not rows:
        await update.message.reply_text("No pending quotes.")
        return

    lines = [f"Pending quotes ({len(rows)}):\n"]
    for row_id, text, utc_str in rows:
        utc_dt = datetime.fromisoformat(utc_str).replace(tzinfo=pytz.utc)
        local_dt = utc_dt.astimezone(TIMEZONE)
        lines.append(f"[{row_id}] {local_dt.strftime('%d %b %Y %H:%M')}\n“{text}”\n")

    await update.message.reply_text("\n".join(lines))


async def cmd_delete(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return

    if not ctx.args:
        await update.message.reply_text("Usage: /delete <id>")
        return

    try:
        quote_id = int(ctx.args[0])
    except ValueError:
        await update.message.reply_text("ID must be a number.")
        return

    with db() as conn:
        cur = conn.execute(
            "DELETE FROM quotes WHERE id=? AND posted=0", (quote_id,)
        )

    if cur.rowcount:
        await update.message.reply_text(f"Quote {quote_id} deleted.")
    else:
        await update.message.reply_text(f"No pending quote with id {quote_id}.")


# ── Scheduler job ─────────────────────────────────────────────────────────────

async def post_due_quotes(application: Application):
    now_utc = datetime.now(pytz.utc).isoformat()
    with db() as conn:
        rows = conn.execute(
            "SELECT id, text FROM quotes WHERE posted=0 AND scheduled_utc <= ?",
            (now_utc,),
        ).fetchall()

        for quote_id, text in rows:
            try:
                await application.bot.send_message(
                    chat_id=GROUP_CHAT_ID, text=text
                )
                conn.execute(
                    "UPDATE quotes SET posted=1 WHERE id=?", (quote_id,)
                )
                logging.info(f"Posted quote {quote_id}")
            except Exception as exc:
                logging.error(f"Failed to post quote {quote_id}: {exc}")


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    init_db()

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("chatid", cmd_chatid))
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("add", cmd_add))
    app.add_handler(CommandHandler("list", cmd_list))
    app.add_handler(CommandHandler("delete", cmd_delete))

    scheduler = AsyncIOScheduler(timezone=pytz.utc)
    scheduler.add_job(post_due_quotes, "interval", minutes=1, args=[app])
    scheduler.start()

    logging.info("Bot started.")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
