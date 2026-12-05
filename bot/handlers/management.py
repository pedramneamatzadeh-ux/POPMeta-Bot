"""Owner-only Telegram management panels."""
import logging
import httpx
from telegram import InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes
from telethon.errors import FloodWaitError, ChannelPrivateError, ChannelInvalidError
from ..keyboards import ib as InlineKeyboardButton, main_menu, DATABASES, STATS, SETTINGS, HELP
from ..panel import check_channel, result_text
from ..services.captions import ChannelNotResolved

log = logging.getLogger(__name__)


def build_handlers(cfg, service):
    def authorized(update):
        return bool(update.effective_user and update.effective_user.id == cfg.owner and update.effective_chat and update.effective_chat.type == 'private')

    async def home(message, edit=False):
        text = ('👑 پنل مدیریت POPMeta\n\n'
                'از اینجا دیتابیس‌ها، همگام‌سازی و بازگردانی را مدیریت کنید.\n'
                'برای مشاهده وضعیت دسترسی، وارد صفحه دیتابیس شوید.')
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton('🗄 مدیریت دیتابیس‌ها', callback_data='list:0')],
            [InlineKeyboardButton('📡 وضعیت اتصال آپلودر', callback_data='api:0')],
            [InlineKeyboardButton('ℹ️ راهنما', callback_data='help:0')],
        ])
        if edit: await message.edit_text(text, reply_markup=keyboard)
        else: await message.reply_text(text, reply_markup=keyboard)

    async def close_panel(context):
        old = context.user_data.pop('panel_message_id', None)
        if old:
            try:
                await context.bot.edit_message_reply_markup(chat_id=cfg.owner, message_id=old, reply_markup=None)
            except Exception:
                log.debug('Previous panel could not be closed')

    async def show_list(send, context, number=0):
        back_home = InlineKeyboardMarkup([[InlineKeyboardButton('🏠 منوی اصلی', callback_data='home:0')]])
        try:
            channels = await service.api.channels()
            context.user_data['channels'] = {int(c['chat_id']): str(c.get('name') or 'دیتابیس') for c in channels if c.get('chat_id')}
            entries = list(context.user_data['channels'].items())
            page = max(0, min(number, max(0, (len(entries)-1)//8)))
            buttons = [[InlineKeyboardButton(f'{"🟢" if service.journal.enabled(chat) else "⚪️"} {name}', style='primary', callback_data=f'db:{chat}')] for chat, name in entries[page*8:page*8+8]]
            nav = []
            if page: nav.append(InlineKeyboardButton('⬅️ قبلی', style='primary', callback_data=f'list:{page-1}'))
            if (page+1)*8 < len(entries): nav.append(InlineKeyboardButton('بعدی ➡️', style='primary', callback_data=f'list:{page+1}'))
            if nav: buttons.append(nav)
            buttons.append([InlineKeyboardButton('🔄 بروزرسانی', callback_data=f'list:{page}'), InlineKeyboardButton('🏠 منوی اصلی', callback_data='home:0')])
            return await send(f'🗄 دیتابیس‌ها | صفحه {page+1}\n\n🟢 فعال  |  ⚪️ متوقف' if entries else 'هیچ دیتابیسی در API تعریف نشده است.', reply_markup=InlineKeyboardMarkup(buttons))
        except httpx.HTTPStatusError as err:
            reason = 'توکن API نامعتبر یا لغو شده است.' if err.response.status_code == 401 else f'API آپلودر خطای HTTP {err.response.status_code} داد.'
            return await send(f'❌ {reason}', reply_markup=back_home)
        except httpx.RequestError:
            return await send('❌ اتصال به API آپلودر برقرار نشد. اجرای API، آدرس و شبکه را بررسی کنید.', reply_markup=back_home)
        except Exception:
            log.exception('Could not read channels')
            return await send('❌ پاسخ API نامعتبر است؛ گزارش سرور را بررسی کنید.', reply_markup=back_home)

    async def menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not authorized(update): return
        await close_panel(context)
        await update.effective_message.reply_text('👋 به ربات POPMeta خوش آمدید.\n\nاز منوی زیر، بخش مورد نظر را انتخاب کنید:', reply_markup=main_menu())

    async def text_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not authorized(update): return
        text, message = update.effective_message.text, update.effective_message
        if text not in (DATABASES, STATS, SETTINGS, HELP): return
        await close_panel(context)
        back = InlineKeyboardMarkup([[InlineKeyboardButton('🏠 منوی اصلی', callback_data='home:0')]])
        sent = None
        if text == DATABASES:
            sent = await show_list(message.reply_text, context)
        elif text == STATS:
            db = service.journal.db
            active = db.execute('SELECT COUNT(*) FROM enabled').fetchone()[0]
            edits = db.execute('SELECT COUNT(*) FROM edits').fetchone()[0]
            observed = db.execute('SELECT COUNT(*) FROM observed').fetchone()[0]
            sent = await message.reply_text(f'📊 آمار ربات\n\n🟢 دیتابیس‌های فعال: {active}\n📝 کپشن‌های قابل بازگردانی: {edits}\n📥 فایل‌های جدید ثبت‌شده: {observed}', reply_markup=back)
        elif text == SETTINGS:
            sent = await message.reply_text('⚙️ تنظیمات\n\nتنظیمات اتصال و زمان‌بندی در فایل .env قرار دارند. فهرست دیتابیس‌ها در آپلودر مدیریت می‌شود.', reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton('📡 بررسی اتصال آپلودر', callback_data='api:0')],
                [InlineKeyboardButton('🗄 مدیریت دیتابیس‌ها', callback_data='list:0')],
                [InlineKeyboardButton('🏠 منوی اصلی', callback_data='home:0')]]))
        elif text == HELP:
            sent = await message.reply_text('ℹ️ راهنما\n\nابتدا از «مدیریت دیتابیس‌ها» کانال را انتخاب و دسترسی را بررسی کنید. با تأیید شما همگام‌سازی شروع می‌شود.\n\nبرای راهنمای بازگردانی و محدودیت‌ها، GUIDE.md را بخوانید.', reply_markup=back)
        if sent:
            context.user_data['panel_message_id'] = sent.message_id

    async def callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
        q = update.callback_query
        if not authorized(update): await q.answer('دسترسی ندارید', show_alert=True); return
        if not q.message or q.message.message_id != context.user_data.get('panel_message_id'):
            await q.answer('این پنل بسته شده است؛ از منوی اصلی دوباره وارد شوید.', show_alert=True); return
        try:
            action, raw = q.data.split(':', 1)
            number = int(raw)
        except (ValueError, AttributeError):
            await q.answer('درخواست نامعتبر', show_alert=True); return
        await q.answer()
        async def reply_panel(text, **kwargs):
            # A long operation may finish after the owner opens another panel.
            # Deliver its result without reopening the old panel in that case.
            if context.user_data.get('panel_message_id') != q.message.message_id:
                kwargs.pop('reply_markup', None)
                return await q.message.reply_text(text, **kwargs)
            sent = await q.message.reply_text(text, **kwargs)
            context.user_data['panel_message_id'] = sent.message_id
            return sent
        back_home = InlineKeyboardMarkup([[InlineKeyboardButton('🏠 پنل اصلی', callback_data='home:0')]])
        if action == 'home':
            await home(q.message, edit=True); return
        if action == 'help':
            await q.edit_message_text('فایل‌های جدید کانال فعال فوراً کپشن اولیه می‌گیرند؛ مشخصات بعداً از آپلودر تکمیل می‌شود. فایل‌های قدیمی بدون آیدی ثبت‌شده قابل کشف نیستند. قبل از عملیات از journal پشتیبان بگیرید.\n\nبازگردانی فقط تغییرات ثبت‌شده این ربات را پوشش می‌دهد.', reply_markup=back_home); return
        if action == 'list':
            await show_list(q.edit_message_text, context, number); return
        if action == 'api':
            try:
                channels = await service.api.channels()
                await q.edit_message_text(f'✅ API آپلودر متصل است.\nتعداد دیتابیس‌ها: {len(channels)}', reply_markup=back_home)
            except httpx.HTTPStatusError as err:
                reason = 'توکن API نامعتبر یا لغو شده است.' if err.response.status_code == 401 else f'API آپلودر خطای HTTP {err.response.status_code} داد.'
                await q.edit_message_text(f'❌ {reason}', reply_markup=back_home)
            except httpx.RequestError:
                await q.edit_message_text('❌ اتصال به API آپلودر برقرار نشد. اجرای API، آدرس و شبکه را بررسی کنید.', reply_markup=back_home)
            except Exception:
                log.exception('Could not read channels')
                await q.edit_message_text('❌ پاسخ API نامعتبر است؛ گزارش سرور را بررسی کنید.', reply_markup=back_home)
            return
        chat = number
        try:
            name = context.user_data.get('channels', {})[chat]
        except KeyError:
            await reply_panel('فهرست منقضی شده است؛ /start را بزنید.'); return
        back_db = InlineKeyboardMarkup([[InlineKeyboardButton('⬅️ بازگشت', callback_data=f'db:{chat}')]])
        if action == 'db':
            enabled = service.journal.enabled(chat)
            tracked = len(service.journal.entries(chat))
            observed = len(service.journal.observed(chat))
            await q.edit_message_text(f'🗄 {name}\n🆔 {chat}\n'
                f'🔄 همگام‌سازی: {"🟢 روشن" if enabled else "⚪️ خاموش"}\n'
                f'📝 کپشن‌های ثبت‌شده برای بازگردانی: {tracked}\n📥 فایل‌های جدید دیده‌شده: {observed}', reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton('🔎 بررسی دسترسی کانال', callback_data=f'check:{chat}')],
                [InlineKeyboardButton('▶️ شروع / همگام‌سازی', callback_data=f'askscan:{chat}')],
                [InlineKeyboardButton('⏸ توقف', callback_data=f'stop:{chat}'), InlineKeyboardButton('↩️ بازگردانی', callback_data=f'askrestore:{chat}')],
                [InlineKeyboardButton('⬅️ دیتابیس‌ها', callback_data='list:0'), InlineKeyboardButton('🏠 پنل اصلی', callback_data='home:0')]])); return
        if action == 'check':
            problem = await check_channel(context.bot, chat)
            if not problem:
                try:
                    await service.resolve_channel(chat)
                    problem = '✅ ربات مدیر کانال است و نشست تلگرام کانال را می‌شناسد. توانایی ویرایش هر پیام را باید در کانال آزمایشی تأیید کنید.'
                except ChannelNotResolved:
                    problem = '⚠️ دسترسی مدیر تأیید شد، اما نشست MTProto کانال را نمی‌شناسد. یک پیام جدید در کانال بفرستید و دوباره بررسی کنید.'
                except Exception:
                    log.exception('Channel session check failed')
                    problem = '⚠️ بررسی نشست تلگرام ناموفق بود؛ شبکه و گزارش سرور را بررسی کنید.'
            await q.edit_message_text(problem, reply_markup=back_db); return
        if action in ('askscan', 'askrestore'):
            text = '⚠️ کپشن فایل‌های این کانال واقعاً تغییر می‌کند. تأیید می‌کنید؟' if action == 'askscan' else '⚠️ همگام‌سازی متوقف و کپشن‌های ثبت‌شده بازگردانده می‌شوند. تأیید می‌کنید؟'
            dest = 'scan' if action == 'askscan' else 'restore'
            await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton('✅ تأیید', callback_data=f'{dest}:{chat}'), InlineKeyboardButton('❌ انصراف', callback_data=f'db:{chat}')]])); return
        if action == 'stop':
            async with service.lock(chat): service.journal.set_enabled(chat, False)
            await q.edit_message_text('⏸ همگام‌سازی متوقف شد.', reply_markup=back_db); return
        if action in ('scan', 'restore'):
            if action == 'scan':
                problem = await check_channel(context.bot, chat)
                if problem:
                    await q.edit_message_text(problem, reply_markup=back_db); return
            await q.edit_message_text('⏳ عملیات شروع شد؛ منتظر بمانید.')
            try:
                result = await (service.scan(chat, enable=True) if action == 'scan' else service.restore(chat))
                await reply_panel('📋 نتیجه عملیات:\n' + result_text(result), reply_markup=back_db)
            except ChannelNotResolved:
                await reply_panel('⚠️ نشست ربات هنوز کانال را نمی‌شناسد. از صفحه دیتابیس «بررسی دسترسی کانال» را بزنید و در زمان روشن بودن برنامه یک پیام در کانال بفرستید.', reply_markup=back_db)
            except (ChannelPrivateError, ChannelInvalidError):
                await reply_panel('❌ نشست ربات به این کانال دسترسی ندارد یا کانال نامعتبر است؛ عضویت و مدیر بودن ربات را بررسی کنید.', reply_markup=back_db)
            except FloodWaitError as err:
                await reply_panel(f'⏳ تلگرام درخواست‌ها را محدود کرد؛ پس از {err.seconds} ثانیه دوباره تلاش کنید.', reply_markup=back_db)
            except httpx.HTTPStatusError as err:
                reason = 'توکن API نامعتبر یا لغو شده است.' if err.response.status_code == 401 else f'API آپلودر خطای HTTP {err.response.status_code} داد.'
                await reply_panel('❌ ' + reason, reply_markup=back_db)
            except httpx.RequestError:
                await reply_panel('❌ ارتباط با API آپلودر برقرار نشد؛ شبکه و اجرای API را بررسی کنید.', reply_markup=back_db)
            except Exception:
                log.exception('Operation failed')
                await reply_panel('❌ عملیات کامل نشد؛ دسترسی کانال و گزارش سرور را بررسی کنید. وضعیت همگام‌سازی را در پنل ببینید.', reply_markup=back_db)

    return menu, text_menu, callback
