"""Owner panel helpers; only a broadcast channel admin can edit others' posts."""
from telegram.error import BadRequest, Forbidden, NetworkError

async def check_channel(bot, chat):
    try:
        member = await bot.get_chat_member(chat, bot.id)
    except (BadRequest, Forbidden):
        return '❌ ربات عضو کانال نیست یا کانال برای آن قابل دسترسی نیست. ربات را به کانال اضافه و مدیر کنید.'
    except NetworkError:
        return '⚠️ ارتباط با تلگرام برقرار نشد. اتصال شبکه را بررسی و دوباره تلاش کنید.'
    if member.status == 'creator':
        return None
    if member.status != 'administrator':
        return '❌ ربات مدیر کانال نیست. آن را مدیر کنید و دسترسی ویرایش پیام‌ها را بدهید.'
    if not member.can_edit_messages:
        return '❌ دسترسی ویرایش پیام‌های دیگران برای ربات فعال نیست. در تنظیمات مدیران کانال آن را فعال کنید.'
    return None


def result_text(result):
    labels = {'discovered': 'فایل‌های شناسایی‌شده', 'edited': 'ویرایش‌شده', 'skipped': 'بدون تغییر', 'conflict': 'تداخل / ردشده',
              'error': 'خطا یا پیام در دسترس نبود', 'restored': 'بازگردانده‌شده',
              'permission': 'خطا: ربات دسترسی ویرایش ندارد',
              'not_authorized': 'خطا: تلگرام اجازه ویرایش این پیام را نداد',
              'expired': 'خطا: زمان مجاز ویرایش پیام تمام شده',
              'rate_limited': 'خطا: محدودیت سرعت تلگرام' }
    return '\n'.join(f'{labels.get(k, k)}: {v}' for k, v in result.items())
