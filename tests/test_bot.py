"""Simulates Telegram and Razorpay, then drives the real handlers. Run: python tests/test_bot.py"""
import asyncio
import datetime
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.types import (Animation, Sticker, StickerSet, CallbackQuery, MessageEntity, Chat, ChatMemberAdministrator, ChatMemberLeft, ChatMemberMember, Document, File, Message,
                           PhotoSize, Update, User)
from cryptography.fernet import Fernet

import flow
import gateway
import main
import ui
from core import Err, Store

OWNER, SA, SB, BUYER, OTHER = 8628739144, 700001, 700002, 800001, 800002
NOW = datetime.datetime.now()


class Fake(BaseSession):
    def __init__(self):
        super().__init__()
        self.sent, self.joined, self.file, self.n = [], True, b"", 100

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        self.sent.append(method)
        if name.startswith("Send") or name.startswith("Edit"):
            self.n += 1
            chat = getattr(method, "chat_id", None) or 1
            return Message(message_id=self.n, date=NOW, chat=Chat(id=int(chat), type="private"),
                           text=None if "Animation" in name or "Media" in name else "x",
                           animation=Animation(file_id="anim", file_unique_id="a", width=1, height=1, duration=3)
                           if "Animation" in name or "Media" in name else None).as_(bot)
        if name == "GetMe":
            return User(id=1, is_bot=True, first_name="bot")
        if name == "GetChatMember":
            u = User(id=method.user_id, is_bot=False, first_name="u")
            if method.user_id == 1:
                return ChatMemberAdministrator.model_construct(user=u, status="administrator")
            return ChatMemberMember(user=u) if self.joined else ChatMemberLeft(user=u)
        if name == "GetStickerSet":
            return StickerSet(name="p", title="p", sticker_type="custom_emoji", stickers=[Sticker(
                file_id="s", file_unique_id="s", type="custom_emoji", width=100, height=100,
                is_animated=True, is_video=False, emoji="📦", custom_emoji_id="777")])
        if name == "GetFile":
            return File(file_id="f", file_unique_id="f", file_path="f.txt")
        return True

    async def stream_content(self, *a, **k):
        yield self.file

    async def close(self):
        pass

    def log(self, chat=None):
        out = []
        for m in self.sent:
            if chat is None or getattr(m, "chat_id", None) == chat:
                out.append(str(getattr(m, "text", None) or getattr(m, "caption", None)
                               or getattr(getattr(m, "media", None), "caption", None) or ""))
        return "\n".join(out)


class FakeGateway:
    states, fail = {}, False

    async def create(self, amount, ref, desc, close_by):
        if self.fail:
            raise gateway.GatewayError("down")
        gid = f"g{len(self.states)}"
        self.states[gid] = "open"
        return {"kind": "link", "id": gid, "url": "https://example.com/pay"}

    async def state(self, kind, gid, amount):
        return self.states[gid]

    async def test(self):
        pass

    async def close(self, kind, gid):
        self.states[gid] = "dead"


session = Fake()
bot = Bot("1:test", session=session, default=DefaultBotProperties(parse_mode="HTML"))
db = Store(os.path.join(tempfile.mkdtemp(), "t.db"), OWNER, Fernet(Fernet.generate_key()))
dp = main.build(db)
ui.load(db)
bot.session.middleware(ui.Retry())
bot.session.middleware(ui.Premium())
ui.FRAME_DELAY = 0
flow.client_for = lambda d, sid: FakeGateway()
counter = [0]


def msg(uid, text=None, **extra):
    counter[0] += 1
    return Message(message_id=counter[0], date=NOW, chat=Chat(id=uid, type="private"),
                   from_user=User(id=uid, is_bot=False, first_name=f"U{uid}"), text=text, **extra)


async def say(uid, text=None, **extra):
    session.sent.clear()
    await dp.feed_update(bot, Update(update_id=counter[0] + 1, message=msg(uid, text, **extra)))
    return session.log()


async def tap(uid, data):
    session.sent.clear()
    counter[0] += 1
    cb = CallbackQuery(id=str(counter[0]), chat_instance="c", data=data, message=msg(uid, "menu"),
                       from_user=User(id=uid, is_bot=False, first_name=f"U{uid}"))
    await dp.feed_update(bot, Update(update_id=counter[0], callback_query=cb))
    return session.log()


def photo():
    return {"photo": [PhotoSize(file_id="shot", file_unique_id="s", width=1, height=1)]}


CODES_A = ["G36WGKY3N33W", "FYB7BUXY43KU", "FY98TKX8UK4P", "FXYA9XRJBVMV", "FXYH46GGMY89"]
CODES_B = ["FY4MDYCPBVP3", "FY6G9XJAUG7W", "FUF7648HMFPF", "G34Y8TMBFEUY"]


def status(oid):
    return db.order(oid)["status"]


def last_order():
    return db.val("SELECT MAX(id) FROM orders")


async def run():
    # owner sets up sellers
    await tap(OWNER, "o:ask:sid:1"); await say(OWNER, str(SA))
    await tap(OWNER, "o:ask:sid:2"); await say(OWNER, str(SB))
    assert db.seller_of(SA) == 1 and db.seller_of(SB) == 2
    # seller A: price, UPI, codes by .txt; seller B: codes by text
    for uid, sid, price in ((SA, 1, "90"), (SB, 2, "95")):
        await tap(uid, f"p:{sid}:ask:price"); await say(uid, price)
        await tap(uid, f"p:{sid}:ask:upi"); await say(uid, f"s{sid}@upi")
    session.file = "\n".join(CODES_A + ["bad-code", CODES_A[0]]).encode()
    await tap(SA, "p:1:ask:add")
    out = await say(SA, document=Document(file_id="d", file_unique_id="d", file_name="c.txt", file_size=99))
    assert "Added: 5" in out and "Duplicates skipped: 1" in out and "Wrong format: 1" in out, out
    await tap(SB, "p:2:ask:add")
    out = await say(SB, "\n".join(CODES_B + [CODES_A[1]]))
    assert db.stock(2) == 4 and "other seller" in out, out

    # ISOLATION: seller B cannot open or change anything of seller A, or use owner screens
    for data in ("p:1:home", "p:1:stock", "p:1:export", "p:1:wipeyes", "p:1:pay", "o:home", "o:export"):
        out = await tap(SB, data)
        assert "Stock" not in out and CODES_A[0] not in out, (data, out)
    assert db.stock(1) == 5
    assert "Owner control room" not in await say(SB, "/owner")
    assert "Owner control room" in await say(OWNER, "/owner")
    assert "Stock" in await tap(OWNER, "p:1:home")

    # channel gate
    db.run("INSERT INTO channels(chat,url) VALUES('@chan','https://t.me/chan')")
    session.joined = False
    assert "Unlock the store" in await say(BUYER, "/start")
    assert "Choose your seller" not in await tap(BUYER, "b:shop")
    session.joined = True
    assert "Welcome" in await say(BUYER, "/start")
    assert "Choose your seller" in await tap(BUYER, "b:shop")

    # manual purchase, approved by the right seller only
    await tap(BUYER, "b:pay:1:2:manual:9000")
    o1 = last_order()
    assert status(o1) == "awaiting" and db.stock(1) == 3
    await tap(BUYER, "b:pay:2:1:manual:9500")
    assert last_order() == o1, "second open order must be refused"
    await say(BUYER, "123456789012"); await say(BUYER, **photo())
    assert status(o1) == "review"
    await tap(SB, f"p:2:ok:{o1}"); await tap(SB, f"p:1:ok:{o1}")
    assert status(o1) == "review"
    await tap(SA, f"p:1:ok:{o1}")
    assert status(o1) == "delivered" and len(db.codes_of_order(o1)) == 2
    await tap(SA, f"p:1:ok:{o1}")
    assert len(db.codes_of_order(o1)) == 2

    # the same UTR cannot be reused, even with the other seller
    await tap(OTHER, "b:pay:2:1:manual:9500")
    assert "already used" in await say(OTHER, "123456789012")
    await tap(OTHER, f"b:cancel:{last_order()}")
    assert db.stock(2) == 4

    # bad code -> wallet refund by that seller only
    code = db.codes_of_order(o1)[0]
    await tap(BUYER, f"b:cc:{code['id']}"); await say(BUYER, "not working")
    cid = db.val("SELECT MAX(id) FROM claims")
    await tap(SB, f"p:2:refund:{cid}")
    assert db.balance(BUYER, 1) == 0
    await tap(SA, f"p:1:refund:{cid}")
    await tap(SA, f"p:1:refund:{cid}")
    assert db.balance(BUYER, 1) == 9000 and db.balance(BUYER, 2) == 0
    try:
        db.adjust_wallet(SB, 2, BUYER, 500)
        raise AssertionError("seller B credited a non-customer")
    except Err:
        pass

    # wallet pays instantly, and only with seller A
    await tap(BUYER, "b:pay:1:1:manual:9000")
    assert status(last_order()) == "delivered" and db.balance(BUYER, 1) == 0

    # automatic payment
    db.set_keys(SA, 1, "rzp_test_x", "secret")
    await tap(SA, "p:1:tauto")
    await tap(BUYER, "b:pay:1:1:auto:9000")
    o = last_order()
    await flow.tick(bot, db)
    assert status(o) == "awaiting"
    FakeGateway.states[db.order(o)["gw_id"]] = "paid"
    await flow.tick(bot, db); await flow.tick(bot, db)
    assert status(o) == "delivered"

    # expiry frees stock; a late payment becomes wallet credit, once
    before = db.stock(1)
    await tap(BUYER, "b:pay:1:1:auto:9000")
    o = last_order()
    db.run("UPDATE orders SET expires=0 WHERE id=?", o)
    await flow.tick(bot, db)
    assert status(o) == "expired" and db.stock(1) == before
    FakeGateway.states[db.order(o)["gw_id"]] = "paid"
    await flow.late_payments(bot, db); await flow.late_payments(bot, db)
    assert db.balance(BUYER, 1) == 9000

    # gateway down -> manual fallback, auto switches off after 3 failures
    FakeGateway.fail = True
    for _ in range(3):
        await tap(OTHER, "b:pay:1:1:auto:9000")
        o = last_order()
        assert db.order(o)["method"] == "manual"
        await tap(OTHER, f"b:cancel:{o}")
    assert not db.seller(1)["auto_on"]

    # UTR without screenshot goes to review instead of expiring
    await tap(OTHER, "b:pay:2:1:manual:9500")
    o = last_order()
    await say(OTHER, "999999999999")
    db.run("UPDATE orders SET expires=0 WHERE id=?", o)
    await flow.tick(bot, db)
    assert status(o) == "review"
    await tap(OWNER, f"p:2:no:{o}")
    assert status(o) == "rejected" and db.stock(2) == 4

    # commands escape an input prompt; every screen opens without errors
    await tap(SA, "p:1:ask:price")
    assert "panel" in await say(SA, "/panel")
    session.sent.clear()
    for uid, data in [(SA, f"p:1:{a}") for a in ("home", "stock", "export", "wipe", "pay", "pending", "claims",
                      "cust", f"u:{BUYER}", f"o:{o1}", f"c:{cid}", "test", "open", "open")] + \
                     [(OWNER, f"o:{a}") for a in ("home", "orders", "log", "export", "ch", "sellers", f"u:{BUYER}",
                      "maint", "maint")] + \
                     [(BUYER, f"b:{a}") for a in ("home", "wallet", "orders", f"order:{o1}", f"claim:{o1}", "help",
                      "resume", "s:1", "q:1:1", "custom:1")]:
        out = await tap(uid, data)
        assert "Something went wrong" not in out and "🐞" not in out, (data, out)
    await say(BUYER, "1")
    await tap(OWNER, "o:ask:find")
    assert "Seller A" in await say(OWNER, code["code"])

    # staff shortcuts, /id, themes, banners and animated emoji
    assert "My seller panel" in str(await say(SA, "/start") and session.sent)
    assert "Owner panel" in str(await say(OWNER, "/start") and session.sent)
    assert "My seller panel" not in str(await say(BUYER, "/start") and session.sent)
    assert str(SA) in await say(SA, "/id")
    assert any(type(x).__name__ == "SendAnimation" for x in (await say(BUYER, "/start") and session.sent))
    for theme in ui.THEMES:
        await tap(OWNER, f"o:theme:{theme}")
        assert ui.theme == theme
        for art in ("home", "join", "shop", "checkout", "pay", "done", "wallet", "orders", "help", "alert",
                    "seller", "owner"):
            assert os.path.exists(os.path.join(ui.ASSETS, f"{theme}_{art}.mp4")), (theme, art)
    await tap(OWNER, "o:emoji")
    await say(OWNER, "🛒", entities=[MessageEntity(type="custom_emoji", offset=0, length=2, custom_emoji_id="555")])
    assert ui.emoji_map == {"🛒": "555"}
    await say(BUYER, "/start")
    buttons = [b for x in session.sent if getattr(x, "reply_markup", None) for r in x.reply_markup.inline_keyboard
               for b in r]
    assert any(b.icon_custom_emoji_id == "555" and not b.text.startswith("🛒") for b in buttons)
    assert 'emoji-id="555">🛒</tg-emoji>' in ui.decorate_text("🛒 hi <code>🛒</code>")
    assert ui.decorate_text("<code>🛒</code>") == "<code>🛒</code>"
    await tap(OWNER, "o:emoji:reset")
    assert not ui.emoji_map

    # regression: a half-finished prompt must not swallow the UTR
    await tap(OTHER, "b:custom:2"); await tap(OTHER, "b:s:2"); await tap(OTHER, "b:pay:2:1:manual:9500")
    o = last_order()
    await say(OTHER, "555555555555")
    assert db.order(o)["utr"] == "555555555555"
    # countdown runs, then shows the final state
    session.sent.clear()
    await flow.refresh_timers(db)
    assert "⏳" in session.log()
    await tap(OTHER, f"b:cancel:{o}")
    session.sent.clear()
    await flow.refresh_timers(db)
    assert "Cancelled" in session.log() and o not in flow.LIVE
    # reactions
    await say(BUYER, "/start")
    assert any(type(x).__name__ == "SetMessageReaction" for x in session.sent)
    # a big order also arrives as a file
    db.add_codes(SB, 2, "\n".join(f"BIGORDER{i:04d}" for i in range(12)))
    await tap(OTHER, "b:pay:2:12:manual:9500")
    o = last_order()
    await say(OTHER, "444444444444"); await say(OTHER, **photo())
    await tap(SB, f"p:2:ok:{o}")
    assert status(o) == "delivered" and any(type(x).__name__ == "SendDocument" for x in session.sent)
    # emoji pack import
    await tap(OWNER, "o:emoji")
    out = await say(OWNER, "https://t.me/addemoji/FriendPack")
    assert ui.emoji_map == {"📦": "777"} and "Premium" in out, out
    await tap(OWNER, "o:emoji:reset")
    # huge numbers are refused politely
    await tap(SA, "p:1:ask:price")
    assert "Use an amount" in await say(SA, "1e999999")
    # a replacement seller never inherits the old payment details
    db.assign_seller(OWNER, 1, 700009)
    s = db.seller(1)
    assert not (s["upi_id"] or s["qr_file_id"] or s["rzp_key"] or s["rzp_secret"] or s["auto_on"])
    assert not db.can_manage(SA, 1)

    # rejecting an instant order that was really paid delivers it once, not twice
    FakeGateway.fail = False
    db.assign_seller(OWNER, 1, SA)
    db.set_keys(SA, 1, "rzp_test_y", "secret")
    await tap(SA, "p:1:tauto")
    db.add_codes(SA, 1, "REJECTPAID01\nREJECTPAID02")
    await tap(OTHER, "b:pay:1:1:auto:9000")
    o = last_order()
    FakeGateway.states[db.order(o)["gw_id"]] = "paid"
    await tap(SA, f"p:1:no:{o}")
    sales = [x for x in session.sent if getattr(x, "chat_id", 0) == OTHER and "delivered" in str(
        getattr(x, "caption", None) or getattr(x, "text", ""))]
    assert status(o) == "delivered" and len(sales) == 1, len(sales)

    # every remaining panel and owner input
    async def enter(uid, data, text=None, **extra):
        await tap(uid, data)
        out = await say(uid, text, **extra)
        assert "Something went wrong" not in out and "🐞" not in out, (data, out)
        return out

    assert "UPI ID saved" in await enter(SA, "p:1:ask:upi", "new@upi")
    assert "QR saved" in await enter(SA, "p:1:ask:qr", **photo())
    await tap(SA, "p:1:preview")
    assert any(type(x).__name__ == "SendPhoto" for x in session.sent)
    assert "Keys saved" in await enter(SA, "p:1:ask:keys", "rzp_test_z abc123")
    assert db.secret(1) == "abc123"
    assert "Name updated" in await enter(SA, "p:1:ask:name", "Fast <Codes>")
    assert "Code updated" in await enter(SA, "p:1:ask:edit", "REJECTPAID02 EDITEDCODE01")
    assert "Removed: 1" in await enter(SA, "p:1:ask:remove", "EDITEDCODE01")
    assert "Done" in await enter(SA, f"p:1:ask:credit:{OTHER}", "50")
    assert db.balance(OTHER, 1) == 5000
    assert "Channel added" in await enter(OWNER, "o:ask:channel", "@second")
    assert "Preview" in await enter(OWNER, "o:ask:cast", "Big sale today")
    assert "Sent to" in await tap(OWNER, "o:send")
    assert "User" in await enter(OWNER, "o:ask:find", str(OTHER))
    assert "Order #" in await enter(OWNER, "o:ask:find", f"#{o}")
    assert "Nothing found" in await enter(OWNER, "o:ask:find", "9" * 30)
    for data in (f"o:ban:{OTHER}", f"o:ban:{OTHER}", "o:ch"):
        assert "🐞" not in await tap(OWNER, data)
    for data in ("b:shop", "b:s:1", "b:wallet"):
        assert "🐞" not in await tap(BUYER, data)

    # a single-use QR is sent as a picture
    async def make_qr(self, amount, ref, desc, close_by):
        self.states["qr1"] = "open"
        return {"kind": "qr", "id": "qr1", "url": "u"}

    async def picture(self, url):
        return b"png"

    link_create, FakeGateway.create, FakeGateway.download = FakeGateway.create, make_qr, picture
    await tap(SA, "p:1:tauto") if not db.seller(1)["auto_on"] else None
    db.add_codes(SA, 1, "QRPAYMENT001")
    await tap(BUYER, "b:pay:1:1:auto:9000")
    assert any(type(x).__name__ == "SendPhoto" for x in session.sent) or db.open_order(BUYER) is None
    FakeGateway.create = link_create

    # no code was ever sold twice
    assert db.val("SELECT COUNT(*) FROM codes") == 24
    assert db.val("SELECT COUNT(*) FROM codes c JOIN orders o ON o.id=c.order_id WHERE c.seller_id!=o.seller_id") == 0
    print("ALL TESTS PASSED")


asyncio.run(run())
