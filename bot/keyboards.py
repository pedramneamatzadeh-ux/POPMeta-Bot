"""Menus in the same reply-keyboard + coloured-inline style as Uploader-Bot."""
from telegram import InlineKeyboardButton, KeyboardButton, ReplyKeyboardMarkup

DATABASES = '🗄 مدیریت دیتابیس‌ها'
STATS = '📊 آمار'
SETTINGS = '⚙️ تنظیمات'
HELP = 'ℹ️ راهنما'


def ib(text, style=None, **kwargs):
    if style is None:
        if 'توقف' in text or 'بازگردانی' in text:
            style = 'primary'
        else:
            style = 'danger' if any(word in text for word in ('بازگشت', 'انصراف', 'منوی اصلی', 'پنل اصلی')) else 'success'
    return InlineKeyboardButton(text, style=style, **kwargs)


def main_menu():
    return ReplyKeyboardMarkup([
        [KeyboardButton(DATABASES, style='success'), KeyboardButton(STATS, style='primary')],
        [KeyboardButton(HELP, style='primary'), KeyboardButton(SETTINGS, style='danger')],
    ], resize_keyboard=True)
