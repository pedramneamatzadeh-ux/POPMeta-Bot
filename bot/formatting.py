"""Explicit Telegram entities for generated captions, using UTF-16 offsets."""
from telethon.tl.types import MessageEntityCode


def generated_entities(text, mid):
    suffix = f'🆔 Message ID: {mid}'
    if not text or '\n💿 Source: ' not in text or not text.endswith(suffix):
        return []  # Captions created by older versions had no entities.
    digits = str(mid)
    offset = len(text[:-len(digits)].encode('utf-16-le')) // 2
    return [MessageEntityCode(offset=offset, length=len(digits))]


def matches_generated(text, entities, candidate, mid):
    return candidate is not None and text == candidate and (entities or []) == generated_entities(candidate, mid)


def is_known_placeholder(mid, *candidates):
    # Earlier releases wrote English placeholders without a Source line.
    from .metadata import caption
    legacy = ('⛩ Anime Name: -\n🏵 Season: -\n✨ Season Episode Count: -\n'
              '🕯 File Episode: -\n🎥 Quality: -\n🏷 Type: -\n🆔 Message ID: ' + str(mid))
    persian = ('🎬 نام انیمه: \n🎞 فصل: \n📺 تعداد اپیزود فصل: \n🔢 اپیزود فایل: \n'
               '🎥 کیفیت: \n🏷 نوع: \n🆔 آیدی عددی پیام: ' + str(mid))
    valid = {caption(mid), legacy, persian}
    return any(value in valid for value in candidates if value is not None)
