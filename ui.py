"""Look and feel: themes, animated banners, coloured buttons, animated emoji."""
import asyncio
import html
import json
import logging
import os
import re

from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramRetryAfter
from aiogram.types import (CallbackQuery, CopyTextButton, FSInputFile, InlineKeyboardButton,
                           InlineKeyboardMarkup, InputMediaAnimation,
                           ReactionTypeEmoji)

GREEN, BLUE, RED = "success", "primary", "danger"
FRAME_DELAY = 0.35
EFFECT_PARTY = "5046509860389126442"
ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
THEMES = {"aurora": ("💜 Aurora", "🟪🟦🟦🟩🟩🟦🟦🟪"), "sunset": ("🧡 Sunset", "🟥🟧🟨🟨🟨🟨🟧🟥"),
          "royal": ("👑 Royal", "🟦🟪🟨🟨🟨🟨🟪🟦"), "neon": ("🌈 Neon", "🟥🟧🟨🟩🟦🟪🟥🟧")}
# normal emoji used by the bot, so an emoji pack can be matched to them
USED_EMOJI = set("🛒 📦 👛 ❓ 🔥 🏪 ⚡ 🧾 ❌ ✅ 🏠 ➕ ➖ ✏ 💵 💳 ⏳ ⚠ 👥 🔴 🟢 🔄 ⬇ 🗑 🖼 🏦 🔑 🧪 👁 ⬅ 👑 🎛 🔎 📜 "
                 "📤 📢 📣 🛠 🎨 ✨ ♻ 📋 🎉 🎟 💎 🔐 ✍ 💰 🚫 🔁 👤 🏅 💸 🆔 🔒".split())
theme = "aurora"
emoji_map: dict = {}  # normal emoji -> animated (custom) emoji id
_file_ids: dict = {}
log = logging.getLogger("ui")
esc = html.escape


def load(db):
    global theme
    theme = db.setting("theme", "aurora")
    if theme not in THEMES:
        theme = "aurora"
    emoji_map.clear()
    emoji_map.update(json.loads(db.setting("emoji", "{}")))


def rs(paise: int) -> str:
    return f"₹{paise // 100}" if paise % 100 == 0 else f"₹{paise / 100:.2f}"


def btn(text, data=None, color=BLUE, url=None, copy=None):
    kw = {"text": text, "style": color}
    if url:
        kw["url"] = url
    elif copy:
        kw["copy_text"] = CopyTextButton(text=copy)
    else:
        kw["callback_data"] = data
    return InlineKeyboardButton(**kw)


def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[list(r) for r in rows if r])


class Card(str):
    """Text that knows which animated banner belongs to it."""
    art = None


def card(title, *lines, art=None):
    out = Card(f"<b>{title}</b>\n{THEMES[theme][1]}\n" + "\n".join(lines))
    out.art = art
    return out


def visible_len(text) -> int:
    """Length as Telegram counts a caption: without tags, in UTF-16 units (most emoji count twice)."""
    return len(html.unescape(re.sub(r"<[^>]+>", "", text)).encode("utf-16-le")) // 2


def _banner(text):
    """(cache key, media) when this text can be a banner caption, else (None, None)."""
    art = getattr(text, "art", None)
    if not art or visible_len(text) > 1000:
        return None, None
    key = (theme, art)
    if key in _file_ids:
        return key, _file_ids[key]
    path = os.path.join(ASSETS, f"{theme}_{art}.mp4")
    return (key, FSInputFile(path)) if os.path.exists(path) else (None, None)


def _remember(key, message):
    animation = getattr(message, "animation", None)
    if animation:
        _file_ids[key] = animation.file_id


async def _send(bot, chat_id, text, markup=None, effect=None):
    key, media = _banner(text)
    if media:
        try:
            msg = await bot.send_animation(chat_id, media, caption=text, reply_markup=markup,
                                           message_effect_id=effect)
            _remember(key, msg)
            return msg
        except TelegramAPIError as e:
            log.warning("banner failed, sending text: %s", e)
            _file_ids.pop(key, None)
    try:
        return await bot.send_message(chat_id, text, reply_markup=markup, message_effect_id=effect)
    except TelegramAPIError:
        if not effect:
            raise
        return await bot.send_message(chat_id, text, reply_markup=markup)


async def show(event, text, markup=None):
    """Change the current screen smoothly; send a new message when that isn't possible."""
    if not isinstance(event, CallbackQuery):
        return await _send(event.bot, event.chat.id, text, markup)
    msg, bot = event.message, event.bot
    has_banner = bool(getattr(msg, "animation", None))
    key, media = _banner(text)
    try:
        if media and has_banner:
            out = await msg.edit_media(InputMediaAnimation(media=media, caption=text), reply_markup=markup)
            _remember(key, out)
            return out
        if not media and has_banner and visible_len(text) <= 1000:
            return await msg.edit_caption(caption=text, reply_markup=markup)
        if not media and getattr(msg, "text", None):
            return await msg.edit_text(text, reply_markup=markup)
    except TelegramAPIError as e:
        if "not modified" in str(e):
            return msg
    out = await _send(bot, event.from_user.id, text, markup)
    if has_banner:
        await drop(msg)
    return out


async def safe_send(bot, chat_id, text, markup=None, photo=None, effect=None):
    """Send without ever crashing the caller (blocked bot, never pressed Start, etc.)."""
    if not chat_id:
        return None
    try:
        if photo:
            return await bot.send_photo(chat_id, photo, caption=text, reply_markup=markup)
        return await _send(bot, chat_id, text, markup, effect)
    except TelegramAPIError as e:
        log.warning("send to %s failed: %s", chat_id, e)
        return None


async def animate(bot, chat_id, label, frames=None):
    """A colourful progress bar. Returns the message so the caller can delete it."""
    frames = frames or ["🟪⬜⬜⬜⬜⬜  ◐", "🟪🟦🟦⬜⬜⬜  ◓", "🟪🟦🟦🟩🟨⬜  ◑", "🟪🟦🟦🟩🟨🟧  ✅"]
    msg = await safe_send(bot, chat_id, f"✨ <b>{label}</b>\n\n{frames[0]}")
    for frame in frames[1:]:
        await asyncio.sleep(FRAME_DELAY)
        try:
            await msg.edit_text(f"✨ <b>{label}</b>\n\n{frame}")
        except (TelegramAPIError, AttributeError):
            break
    return msg


async def drop(msg):
    try:
        await msg.delete()
    except (TelegramAPIError, AttributeError):
        pass


async def react(message, emoji):
    """An animated reaction on the person's own message."""
    try:
        await message.bot.set_message_reaction(message.chat.id, message.message_id,
                                               reaction=[ReactionTypeEmoji(emoji=emoji)])
    except (TelegramAPIError, AttributeError):
        pass


class Retry(BaseRequestMiddleware):
    """When Telegram says "slow down", wait and send again instead of losing the message."""

    async def __call__(self, make_request, bot, method):
        try:
            return await make_request(bot, method)
        except TelegramRetryAfter as e:
            if e.retry_after > 15 or type(method).__name__ == "GetUpdates":
                raise
            await asyncio.sleep(e.retry_after)
            return await make_request(bot, method)


# ---------- animated (custom) emoji ----------
def _pattern(base):
    return r"(?<!\u200d)" + re.escape(base) + r"\ufe0f?(?!\u200d)"


def decorate_text(text):
    if "<tg-emoji" in text:
        return text
    pattern = re.compile("|".join(f"({_pattern(k)})" for k in emoji_map))
    ids = list(emoji_map.values())
    parts = re.split(r"(<code>.*?</code>|<pre>.*?</pre>|<[^>]+>)", text, flags=re.S)
    for i in range(0, len(parts), 2):  # even items are plain text
        parts[i] = pattern.sub(lambda m: f'<tg-emoji emoji-id="{ids[m.lastindex - 1]}">{m.group()}</tg-emoji>',
                               parts[i])
    return "".join(parts)


def decorate_markup(markup):
    rows = []
    for row in markup.inline_keyboard:
        new = []
        for b in row:
            for base, emoji_id in emoji_map.items():
                m = re.match(_pattern(base), b.text)
                if m and b.text[m.end():].strip():
                    b = b.model_copy(update={"text": b.text[m.end():].strip(), "icon_custom_emoji_id": emoji_id})
                    break
            new.append(b)
        rows.append(new)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def decorate(method):
    update = {}
    for field in ("text", "caption"):
        value = getattr(method, field, None)
        if isinstance(value, str):
            update[field] = decorate_text(value)
    media = getattr(method, "media", None)
    if media is not None and isinstance(getattr(media, "caption", None), str):
        update["media"] = media.model_copy(update={"caption": decorate_text(media.caption)})
    if isinstance(getattr(method, "reply_markup", None), InlineKeyboardMarkup):
        update["reply_markup"] = decorate_markup(method.reply_markup)
    return method.model_copy(update=update)


class Premium(BaseRequestMiddleware):
    """Swaps in animated emoji on the way out; falls back to normal ones if Telegram refuses."""
    TARGETS = {"SendMessage", "EditMessageText", "SendAnimation", "SendPhoto", "EditMessageMedia",
               "EditMessageCaption", "EditMessageReplyMarkup"}

    async def __call__(self, make_request, bot, method):
        if not emoji_map or type(method).__name__ not in self.TARGETS:
            return await make_request(bot, method)
        try:
            return await make_request(bot, decorate(method))
        except TelegramBadRequest as e:
            if not any(word in str(e).lower() for word in ("emoji", "entit", "icon")):
                raise
            log.warning("animated emoji refused: %s", e)
            return await make_request(bot, method)
