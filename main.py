"""Start the bot:  python main.py"""
import asyncio
import logging
import os

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, BotCommandScopeChat, ErrorEvent
from cryptography.fernet import Fernet
from dotenv import load_dotenv

import buyer
import flow
import owner
import panel
import ui
from core import Err, Store
from ui import esc, safe_send

log = logging.getLogger("bot")
HERE = os.path.dirname(os.path.abspath(__file__))


def data_dir():
    """Where store.db and secret.key live: a Railway volume if attached, else next to the code."""
    return os.getenv("DATA_DIR") or os.getenv("RAILWAY_VOLUME_MOUNT_PATH") or HERE


def load_key(path):
    if not os.path.exists(path):
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600), "wb") as f:
            f.write(Fernet.generate_key())
    with open(path, "rb") as f:
        return Fernet(f.read())


async def on_error(event: ErrorEvent, db: Store, bot: Bot):
    update, error = event.update, event.exception
    cb, msg = update.callback_query, update.message
    harmless = ("query is too old", "message is not modified")
    if isinstance(error, TelegramForbiddenError) or (
            isinstance(error, TelegramBadRequest) and any(x in str(error) for x in harmless)):
        return True
    expected = isinstance(error, Err)
    text = str(error) if expected else "Something went wrong. Please try again."
    if not expected:
        log.error("update failed", exc_info=error)
        await safe_send(bot, db.owner_id, f"🐞 Error: {esc(type(error).__name__)}: {esc(str(error))[:300]}")
    try:
        if cb:
            await cb.answer(text[:190], show_alert=True)
        elif msg:
            await msg.answer(esc(text))
    except TelegramAPIError:
        pass
    return True


def build(db: Store) -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage(), db=db)
    dp.message.outer_middleware(buyer.Gate())
    dp.callback_query.outer_middleware(buyer.Gate())
    # order matters: commands first, then input states, then the catch-all
    commands_first = [owner.router, panel.router, buyer.router, buyer.fallback]
    for r in commands_first:
        dp.include_router(r)
    dp.errors.register(on_error)
    return dp


async def set_menus(bot, db):
    start = BotCommand(command="start", description="Open the store")
    seller = BotCommand(command="panel", description="Seller panel")
    boss = BotCommand(command="owner", description="Owner panel")
    await bot.set_my_commands([start])
    menus = {s["tg_id"]: [start, seller] for s in db.sellers() if s["tg_id"]}
    menus[db.owner_id] = [start, boss, seller]
    for chat, commands in menus.items():
        try:
            await bot.set_my_commands(commands, scope=BotCommandScopeChat(chat_id=chat))
        except TelegramAPIError:
            log.warning("menu not set for %s (they must press Start first)", chat)


async def main():
    load_dotenv(os.path.join(HERE, ".env"), encoding="utf-8-sig")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise SystemExit("Set BOT_TOKEN in the service variables (or in .env when running locally).")
    db = Store(os.path.join(data_dir(), "store.db"), int(os.getenv("OWNER_ID", "8628739144")),
               load_key(os.path.join(data_dir(), "secret.key")))
    for sid, env in ((1, "SELLER_A_ID"), (2, "SELLER_B_ID")):
        if os.getenv(env) and not db.seller(sid)["tg_id"]:
            db.assign_seller(db.owner_id, sid, int(os.getenv(env)))
    bot = Bot(token, default=DefaultBotProperties(parse_mode="HTML"))
    ui.load(db)
    bot.session.middleware(ui.Retry())
    bot.session.middleware(ui.Premium())
    dp = build(db)
    await set_menus(bot, db)
    task = asyncio.create_task(flow.worker(bot, db))
    try:
        await dp.start_polling(bot, allowed_updates=["message", "callback_query"])
    finally:
        task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
