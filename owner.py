"""Owner panel: sees and controls everything."""
import asyncio
import csv
import io
import json
import os
import re
import sqlite3
import tempfile
import time

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (BotCommand, BotCommandScopeChat, BufferedInputFile, CallbackQuery,
                           FSInputFile, Message)

import flow
import ui
from core import CODE_RE, Err, Store
from ui import BLUE, GREEN, RED, btn, card, esc, kb, rs, safe_send, show

router = Router()


class Own(StatesGroup):
    value = State()


BACK = [btn("⬅️ Owner panel", "o:home", BLUE)]


def home_screen(db: Store):
    lines = [f"Users: <b>{db.val('SELECT COUNT(*) FROM users')}</b>"]
    for s in db.sellers():
        st = db.stats(s["id"])
        lines += ["", f"🏪 <b>{esc(s['name'])}</b> (<code>{s['tg_id'] or 'ID not set'}</code>)",
                  f"{rs(s['price'])} · stock {st['stock']} · sold {st['sold']}",
                  f"24h {rs(st['sales24'])} · total {rs(st['sales'])}",
                  f"pending {st['pending']} · reports {st['claims']}"]
    maint = db.setting("maintenance") == "1"
    return card("👑 Owner control room", *lines, art="owner"), kb(
        [btn(f"🎛 {s['name']}", f"p:{s['id']}:home", GREEN) for s in db.sellers()],
        [btn("🧾 All orders", "o:orders", BLUE), btn("🔎 Find anything", "o:ask:find", GREEN)],
        [btn("📜 Activity log", "o:log", BLUE), btn("📤 Export + backup", "o:export", BLUE)],
        [btn("📢 Channels", "o:ch", BLUE), btn("🧑‍💼 Sellers", "o:sellers", BLUE)],
        [btn("📣 Broadcast", "o:ask:cast", GREEN),
         btn("🛠 Maintenance ON" if maint else "🛠 Maintenance OFF", "o:maint", RED if maint else GREEN)],
        [btn("🎨 Theme", "o:theme", GREEN), btn("✨ Animated emoji", "o:emoji", RED)])


@router.message(Command("owner"))
async def owner_cmd(m: Message, state: FSMContext, db: Store):
    await state.clear()
    if m.from_user.id != db.owner_id:
        return await m.answer("Send /start to use the store.")
    await show(m, *home_screen(db))


def user_view(db: Store, uid):
    u = db.one("SELECT * FROM users WHERE id=?", uid)
    if not u:
        raise Err("User not found.")
    wallets = [f"{esc(s['name'])}: {rs(db.balance(uid, s['id']))}" for s in db.sellers()]
    history = [f"#{o['id']} · S{o['seller_id']} · {o['qty']} · {rs(o['total'])} · {o['status']}"
               for o in db.all("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 10", uid)]
    return card("👤 User", flow.who(db, uid), "", *wallets, "", *history), kb(
        [btn(f"💰 {s['name']} wallet", f"p:{s['id']}:u:{uid}", GREEN) for s in db.sellers()],
        [btn("✅ Unban" if u["banned"] else "🚫 Ban", f"o:ban:{uid}", GREEN if u["banned"] else RED)], BACK)


def find(db: Store, text):
    query = text.strip()
    if CODE_RE.match(query.upper()):
        c = db.one("SELECT * FROM codes WHERE code=?", query.upper())
        if c:
            lines = [f"<code>{c['code']}</code>", f"Seller: {esc(db.seller(c['seller_id'])['name'])}",
                     f"Status: {c['status']}", f"Added by: {flow.who(db, c['added_by'])}"]
            if c["order_id"]:
                o = db.order(c["order_id"])
                lines += [f"Order: #{o['id']}", f"Buyer: {flow.who(db, o['user_id'])}"]
            return card("🎟 Code", *lines), kb(BACK)
    if query.startswith("#") and query[1:].isdecimal():
        o = db.order(int(query[1:]))
        codes = [f"<code>{c['code']}</code>" for c in db.codes_of_order(o["id"])]
        return card(f"Order #{o['id']} · {o['status']}", f"Buyer: {flow.who(db, o['user_id'])}",
                    f"Seller: {esc(db.seller(o['seller_id'])['name'])}",
                    f"{o['method']} · total {rs(o['total'])} · wallet {rs(o['wallet_used'])} · paid {rs(o['due'])}",
                    f"UTR: <code>{o['utr'] or '-'}</code>", *codes), kb(
            [btn("👤 Buyer", f"o:u:{o['user_id']}", BLUE), btn("Open order", f"p:{o['seller_id']}:o:{o['id']}", GREEN)],
            BACK)
    if query.isdecimal() and len(query) <= 15:
        return user_view(db, int(query))
    uid = db.val("SELECT id FROM users WHERE lower(username)=?", query.lstrip("@").lower())
    if uid:
        return user_view(db, uid)
    raise Err("Nothing found. Send a code, #order, user ID or @username.")


def channel_menu(db: Store):
    rows = db.all("SELECT * FROM channels ORDER BY id")
    return card("📢 Required channels", *([esc(r["chat"]) for r in rows] or ["None yet."])), kb(
        *[[btn(f"🗑 Remove {r['chat']}", f"o:chdel:{r['id']}", RED)] for r in rows],
        [btn("➕ Add channel", "o:ask:channel", GREEN)], BACK)


async def export_all(c: CallbackQuery, db: Store):
    for name, sql in (("codes.csv", "SELECT * FROM codes"), ("orders.csv", "SELECT * FROM orders"),
                      ("wallet.csv", "SELECT * FROM ledger")):
        cur = db.run(sql)
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow([d[0] for d in cur.description])
        writer.writerows(tuple(r) for r in cur.fetchall())
        await c.bot.send_document(db.owner_id, BufferedInputFile(out.getvalue().encode(), name))
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, f"backup-{int(time.time())}.db")
        copy = sqlite3.connect(path)
        db.db.backup(copy)
        copy.close()
        await c.bot.send_document(db.owner_id, FSInputFile(path))


@router.callback_query(F.data.startswith("o:"))
async def owner(c: CallbackQuery, state: FSMContext, db: Store):
    db.require_owner(c.from_user.id)
    await state.clear()
    _, action, *args = c.data.split(":")
    arg = args[0] if args else None
    if action == "home":
        await show(c, *home_screen(db))
    elif action == "maint":
        db.set_setting("maintenance", "0" if db.setting("maintenance") == "1" else "1")
        await show(c, *home_screen(db))
    elif action == "theme":
        if arg in ui.THEMES:
            db.set_setting("theme", arg)
            ui.load(db)
        await show(c, card("🎨 Store theme", f"Now: <b>{ui.THEMES[ui.theme][0]}</b>",
                           "Changes banners and dividers for everyone.", art="home"),
                   kb(*[[btn(label, f"o:theme:{key}", GREEN if key == ui.theme else BLUE)]
                        for key, (label, _) in ui.THEMES.items()], BACK))
    elif action == "emoji":
        if arg == "reset":
            db.set_setting("emoji", "{}")
            ui.load(db)
        else:
            await state.set_state(Own.value)
            await state.update_data(kind="emoji")
        await show(c, card("✨ Animated emoji", f"Active: <b>{len(ui.emoji_map)}</b>", "",
                           "Send premium emoji (typed, or forwarded from a friend),",
                           "or paste a pack link like <code>t.me/addemoji/NAME</code>.",
                           "Emoji used most: 🛒 📦 👛 ❓ 🔥 🏪 ⚡ 🧾 ❌ ✅ 🏠 ➕ 💵 💳 👥 🎉 🎟", "",
                           "<i>Needs Telegram Premium on the account that created the bot.</i>"),
                   kb([btn("♻️ Reset", "o:emoji:reset", RED)], BACK))
    elif action == "orders":
        rows = db.all("SELECT * FROM orders ORDER BY id DESC LIMIT 25")
        await show(c, card("🧾 Latest orders", *[
            f"#{o['id']} · S{o['seller_id']} · <code>{o['user_id']}</code> · {o['qty']} · {rs(o['due'])} · "
            f"{o['method']} · {o['status']}" for o in rows]), kb([btn("🔎 Find", "o:ask:find", GREEN)], BACK))
    elif action == "log":
        rows = db.all("SELECT * FROM audit ORDER BY id DESC LIMIT 20")
        await show(c, card("📜 Activity", *[
            f"{time.strftime('%d/%m %H:%M', time.gmtime(r['at'] + 19800))} · <code>{r['actor']}</code> · "
            f"S{r['seller_id'] or '-'} · {r['action']} {esc(r['detail'][:60])}" for r in rows]), kb(BACK))
    elif action == "export":
        await c.answer("Preparing files…")
        return await export_all(c, db)
    elif action == "ch":
        await show(c, *channel_menu(db))
    elif action == "chdel":
        db.run("DELETE FROM channels WHERE id=?", int(arg))
        await show(c, *channel_menu(db))
    elif action == "sellers":
        rows = []
        for s in db.sellers():
            rows.append([btn(f"🆔 Set {s['name']} ID", f"o:ask:sid:{s['id']}", GREEN),
                         btn(f"✏️ Rename {s['name']}", f"p:{s['id']}:ask:name", BLUE)])
        await show(c, card("🧑‍💼 Sellers", *[f"{esc(s['name'])}: <code>{s['tg_id'] or 'not set'}</code>"
                                             for s in db.sellers()]), kb(*rows, BACK))
    elif action == "u":
        await show(c, *user_view(db, int(arg)))
    elif action == "ban":
        db.run("UPDATE users SET banned=1-banned WHERE id=?", int(arg))
        db.audit(c.from_user.id, None, "toggle_ban", arg)
        await show(c, *user_view(db, int(arg)))
    elif action == "ask":
        prompts = {"find": "Send a code, <code>#order</code>, user ID or @username.",
                   "cast": "Send the message to broadcast.",
                   "channel": "Public: <code>@channel</code>\nPrivate: <code>-100123... https://t.me/+invite</code>\n"
                              "The bot must be an admin there.",
                   "sid": "Send the seller's numeric Telegram ID."}
        await state.set_state(Own.value)
        await state.update_data(kind=arg, target=args[1] if len(args) > 1 else None)
        await show(c, prompts[arg], kb([btn("❌ Cancel", "o:home", RED)]))
    elif action == "send":
        text = db.setting("broadcast")
        if not text:
            raise Err("Nothing to send.")
        db.set_setting("broadcast", "")
        await c.answer("Sending…")
        sent = 0
        for row in db.all("SELECT id FROM users WHERE banned=0"):
            sent += bool(await safe_send(c.bot, row["id"], text))
            await asyncio.sleep(0.05)
        return await safe_send(c.bot, db.owner_id, f"📣 Sent to {sent} user(s).", kb(BACK))
    await c.answer()


@router.message(Own.value, F.text, ~F.text.startswith("/"))
async def owner_input(m: Message, state: FSMContext, db: Store):
    db.require_owner(m.from_user.id)
    d = await state.get_data()
    kind, text = d["kind"], m.text.strip()
    if kind == "emoji":
        link = re.search(r"t\.me/addemoji/(\w+)", text)
        found = {}
        if link:
            try:
                pack = await m.bot.get_sticker_set(link[1])
            except TelegramAPIError:
                raise Err("I couldn't open that emoji pack.")
            for sticker in pack.stickers:
                base = (sticker.emoji or "").replace("\ufe0f", "")
                if sticker.custom_emoji_id and base in ui.USED_EMOJI:
                    found.setdefault(base, sticker.custom_emoji_id)
        else:
            for e in m.entities or []:
                if e.type == "custom_emoji":
                    found[e.extract_from(m.text).replace("\ufe0f", "")] = e.custom_emoji_id
        if not found:
            raise Err("Send premium emoji, or a t.me/addemoji/... pack link.")
        db.set_setting("emoji", json.dumps({**ui.emoji_map, **found}))
        ui.load(db)
        await state.clear()
        test = await m.answer("Test: " + " ".join(list(found)[:20]))
        shows = any(e.type == "custom_emoji" for e in (test.entities or []))
        verdict = ("✅ Animated emoji are working." if shows else
                   "⚠️ Telegram showed normal emoji. The account that created this bot needs Telegram Premium.")
        return await m.answer(f"Saved {len(found)}.\n{verdict}", reply_markup=kb(BACK))
    if kind == "find":
        screen = find(db, text)
        await state.clear()
        return await show(m, *screen)
    if kind == "cast":
        db.set_setting("broadcast", m.html_text)
        await state.clear()
        return await m.answer(f"<b>Preview</b>\n\n{m.html_text}", reply_markup=kb(
            [btn("✅ Send to everyone", "o:send", GREEN), btn("❌ Cancel", "o:home", RED)]))
    if kind == "sid":
        if not re.fullmatch(r"\d{5,15}", text):
            raise Err("Send digits only.")
        db.assign_seller(m.from_user.id, int(d["target"]), int(text))
        try:
            await m.bot.set_my_commands(
                [BotCommand(command="start", description="Open the store"),
                 BotCommand(command="panel", description="Seller panel")],
                scope=BotCommandScopeChat(chat_id=int(text)))
        except TelegramAPIError:
            pass  # they haven't pressed Start yet; /panel still works
        reply = ("✅ Seller set. Ask them to press /start, then /panel.\n"
                 "If you replaced someone, their UPI, QR and keys were removed.")
    else:
        parts = text.split()
        chat = parts[0]
        if chat.startswith("@"):
            url = f"https://t.me/{chat[1:]}"
        elif chat.startswith("-100") and len(parts) == 2 and parts[1].startswith("https://t.me/"):
            url = parts[1]
        else:
            raise Err("Wrong format.")
        try:
            me = await m.bot.me()
            member = await m.bot.get_chat_member(chat, me.id)
        except TelegramAPIError:
            raise Err("I can't see that channel. Add me as admin first.")
        if member.status != "administrator":
            raise Err("Make me an admin in that channel first.")
        db.run("INSERT OR REPLACE INTO channels(chat,url) VALUES(?,?)", chat, url)
        reply = "📢 Channel added."
    await state.clear()
    await m.answer(reply, reply_markup=kb(BACK))
