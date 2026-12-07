"""Owner-only Telegram management panels."""
import logging
import asyncio
import io
import re
import httpx
from telegram import InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes
from telethon.errors import FloodWaitError, ChannelPrivateError, ChannelInvalidError
from ..keyboards import ib as InlineKeyboardButton, main_menu, DATABASES, STATS, SETTINGS, HELP
from ..panel import check_channel, result_text
from ..services.captions import ChannelNotResolved

log = logging.getLogger(__name__)


def build_handlers(cfg, service, jobs):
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
        waiting = context.user_data.get('discovery_input')
        if waiting is not None and text not in (DATABASES, STATS, SETTINGS, HELP):
            translated = text.strip().translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789'))
            match = re.fullmatch(r'(?:https?://t\.me/c/(\d+)/)?(\d+)(?:/)?', translated)
            if not match or (match.group(1) and str(waiting) != '-100' + match.group(1)):
                await message.reply_text('❌ فقط آیدی عددی آخرین پیام یا لینک خصوصی همان کانال را بفرستید. برای خروج، یکی از دکمه‌های منوی اصلی را بزنید.'); return
            end = int(match.group(2))
            if not 1 <= end <= 2147483647:
                await message.reply_text('❌ آیدی پیام معتبر نیست.'); return
            context.user_data.pop('discovery_input', None)
            context.user_data['discovery_limit'] = (waiting, end)
            sent = await message.reply_text(f'🔎 بررسی آیدی‌های ۱ تا {end} ممکن است طولانی و محدود به سرعت تلگرام باشد. فقط فایل‌ها ثبت می‌شوند و کپشنی تغییر نمی‌کند. همگام‌سازی این کانال متوقف می‌شود. ادامه می‌دهید؟', reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton('✅ تأیید بررسی', callback_data=f'discover:{waiting}'), InlineKeyboardButton('❌ انصراف', callback_data=f'db:{waiting}')]]))
            context.user_data['panel_message_id'] = sent.message_id
            return
        if text not in (DATABASES, STATS, SETTINGS, HELP): return
        context.user_data.pop('discovery_input', None)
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
        if action != 'askdiscover': context.user_data.pop('discovery_input', None)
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
        selected_job = None
        if action in ('progressid', 'resumeid', 'cancelid', 'askcancelid', 'failuresid'):
            selected_job = service.journal.job(number)
            if not selected_job:
                await q.edit_message_text('عملیات مورد نظر پیدا نشد.', reply_markup=back_home); return
            chat = selected_job[1]
        else:
            chat = number
        try:
            name = context.user_data.get('channels', {})[chat]
        except KeyError:
            await reply_panel('فهرست منقضی شده است؛ /start را بزنید.'); return
        back_db = InlineKeyboardMarkup([[InlineKeyboardButton('⬅️ بازگشت', callback_data=f'db:{chat}')]])
        if action == 'db':
            enabled = service.journal.enabled(chat)
            tracked = service.journal.db.execute('SELECT COUNT(*) FROM edits WHERE chat=?', (chat,)).fetchone()[0]
            observed = service.journal.db.execute('SELECT COUNT(*) FROM observed WHERE chat=?', (chat,)).fetchone()[0]
            job = service.journal.latest_job(chat)
            job_line = f'\n📋 عملیات: {job[1]} | {job[2]}' if job else ''
            blocked_sync = service.journal.global_active_job() or service.journal.db.execute("SELECT 1 FROM jobs WHERE status='suspended' LIMIT 1").fetchone()
            monitor_line = f'\n⏱ فاصله پایش: {service.cfg.interval} ثانیه' if enabled else ''
            if enabled and blocked_sync:
                monitor_line += '\n⏳ بررسی دوره‌ای ممکن است منتظر پایان یا ادامه عملیات سنگین باشد.'
            await q.edit_message_text(f'🗄 {name}\n🆔 {chat}\n'
                f'🔄 همگام‌سازی: {"🟢 روشن" if enabled else "⚪️ خاموش"}\n'
                f'📝 کپشن‌های ثبت‌شده برای بازگردانی: {tracked}\n📥 فایل‌های جدید دیده‌شده: {observed}{job_line}{monitor_line}', reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton('🔎 بررسی دسترسی کانال', callback_data=f'check:{chat}')],
                [InlineKeyboardButton('🔴 خاموش کردن پایش خودکار' if enabled else '🟢 روشن کردن پایش خودکار', style='primary' if enabled else 'success', callback_data=f'monoff:{chat}' if enabled else f'monask:{chat}')],
                [InlineKeyboardButton('▶️ شروع / همگام‌سازی', callback_data=f'askscan:{chat}'), InlineKeyboardButton('🔄 بررسی مجدد آیدی‌ها', callback_data=f'askrescan:{chat}')],
                [InlineKeyboardButton('📋 فایل‌های بدون مشخصات', callback_data=f'unknown:{chat}')],
                [InlineKeyboardButton('🔍 شناسایی فایل‌های قدیمی', callback_data=f'askdiscover:{chat}')],
                [InlineKeyboardButton('📊 پیشرفت و خطاها', callback_data=f'progress:{chat}')],
                [InlineKeyboardButton('⏸ توقف', style='primary', callback_data=f'stop:{chat}'), InlineKeyboardButton('↩️ بازگردانی', style='primary', callback_data=f'askrestore:{chat}')],
                [InlineKeyboardButton('⬅️ دیتابیس‌ها', callback_data='list:0'), InlineKeyboardButton('🏠 پنل اصلی', callback_data='home:0')]])); return
        if action == 'monask':
            interval = getattr(service.cfg, 'interval', 120)
            await q.edit_message_text(f'⚠️ پایش خودکار روشن شود؟ فایل‌های جدید در کانال واقعاً کپشن می‌گیرند و دیتابیس آپلودر هر {interval} ثانیه برای اسکن بررسی می‌شود. عملیات سنگین دیگر ممکن است همگام‌سازی را به تأخیر بیندازد.', reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton('✅ روشن کن', callback_data=f'monon:{chat}'), InlineKeyboardButton('❌ انصراف', callback_data=f'db:{chat}')]])); return
        if action == 'monoff':
            jobs.pause(chat)
            await q.edit_message_text('⏸ پایش خودکار این کانال خاموش شد؛ عملیات جاری همان کانال هم بعد از درخواست فعلی متوقف می‌شود.', reply_markup=back_db); return
        if action == 'monon':
            blocked = service.journal.db.execute("SELECT 1 FROM jobs WHERE chat=? AND (status IN ('paused','suspended') OR (status IN ('running','queued') AND kind IN ('restore','discover'))) LIMIT 1", (chat,)).fetchone()
            if blocked or chat in jobs.preparing:
                await q.edit_message_text('⚠️ عملیات متوقف‌شده یا بازگردانی/شناسایی در این کانال وجود دارد؛ ابتدا آن را ادامه دهید یا لغو کنید.', reply_markup=back_db); return
            problem = await check_channel(context.bot, chat)
            if problem:
                await q.edit_message_text(problem, reply_markup=back_db); return
            generation = jobs.generation.get(chat, 0)
            try:
                await service.resolve_channel(chat)
                await service.api.channels()
                # Repeat the guard after the network calls; another handler may
                # have started a restoration while access was being checked.
                async with service.lock(chat):
                    blocked = service.journal.db.execute("SELECT 1 FROM jobs WHERE chat=? AND (status IN ('paused','suspended') OR (status IN ('running','queued') AND kind IN ('restore','discover'))) LIMIT 1", (chat,)).fetchone()
                    invalidated = blocked or chat in jobs.preparing or jobs.generation.get(chat, 0) != generation
                    if not invalidated:
                        service.journal.set_enabled(chat, True)
                        service.journal.mark_monitor_attempt(chat, 0)
                if invalidated:
                    await q.edit_message_text('⚠️ وضعیت عملیات تغییر کرد؛ ابتدا پیشرفت را بررسی کنید.', reply_markup=back_db); return
                await q.edit_message_text('✅ پایش روشن شد. فایل‌های جدید پس از دریافت پردازش می‌شوند؛ اسکن آپلودر در اولین فرصت انجام می‌شود. اگر عملیات سنگین فعال یا محفوظ باشد اسکن منتظر می‌ماند.', reply_markup=back_db)
            except ChannelNotResolved:
                await q.edit_message_text('⚠️ نشست ربات کانال را نمی‌شناسد؛ یک پیام آزمایشی در کانال بفرستید و دسترسی را بررسی کنید.', reply_markup=back_db)
            except httpx.HTTPStatusError as err:
                await q.edit_message_text(f'❌ API آپلودر خطای HTTP {err.response.status_code} داد؛ پایش روشن نشد.', reply_markup=back_db)
            except httpx.RequestError:
                await q.edit_message_text('❌ ارتباط با API آپلودر برقرار نشد؛ پایش روشن نشد.', reply_markup=back_db)
            except Exception:
                log.exception('Could not enable monitoring')
                await q.edit_message_text('❌ بررسی پایش ناموفق بود؛ گزارش سرور را بررسی کنید.', reply_markup=back_db)
            return
        if action == 'askdiscover':
            context.user_data['discovery_input'] = chat
            await q.edit_message_text('🔍 شناسایی فایل‌های قدیمی\n\nآیدی عددی آخرین پیام کانال یا لینک خصوصی همان پیام را بفرستید. ربات از ۱ تا آن آیدی بررسی می‌کند. آیدی آخر باید دستی مشخص شود؛ ربات به تاریخچهٔ کامل کانال دسترسی ندارد. این عملیات صرفاً فایل‌ها را ثبت می‌کند و ممکن است طولانی باشد.\n\nبرای انصراف از منوی اصلی استفاده کنید.', reply_markup=back_db); return
        if action in ('unknown', 'unprev', 'unnext'):
            try:
                if action == 'unknown':
                    records = await service.api.uploads(chat, status=None)
                    registered, invalid = set(), 0
                    for row in records:
                        ids = row.get('channel_message_ids')
                        if row.get('channel_messages_parse_ok') is not True or not isinstance(ids, list) or any(not isinstance(i, int) or isinstance(i, bool) or i <= 0 for i in ids):
                            invalid += 1; continue
                        registered.update(ids)
                    values = sorted(set(service.journal.observed(chat)) - registered)
                    context.user_data['unknown_files'] = (chat, values, invalid, 0)
                current = context.user_data.get('unknown_files')
                if not current or current[0] != chat:
                    await q.edit_message_text('فهرست منقضی شده است؛ دوباره آن را باز کنید.', reply_markup=back_db); return
                _, values, invalid, page = current
                page = max(0, min(page + (-1 if action == 'unprev' else 1 if action == 'unnext' else 0), max(0,(len(values)-1)//15)))
                context.user_data['unknown_files'] = (chat, values, invalid, page)
                prefix = str(chat)[4:] if str(chat).startswith('-100') else None
                lines = [f'{mid} — https://t.me/c/{prefix}/{mid}' if prefix else str(mid) for mid in values[page*15:page*15+15]]
                text = f'📋 فایل‌های شناسایی‌شده بدون رکورد آپلودر: {len(values)} | صفحه {page+1}\n' + ('⚠️ برخی رکوردهای آپلودر آیدی نامعتبر دارند؛ نتایج قطعی نیستند.\n' if invalid else '') + ('\n'.join(lines) if lines else 'فایلی پیدا نشد.')
                nav = []
                if page: nav.append(InlineKeyboardButton('⬅️ قبلی', callback_data=f'unprev:{chat}'))
                if (page+1)*15 < len(values): nav.append(InlineKeyboardButton('بعدی ➡️', callback_data=f'unnext:{chat}'))
                buttons = ([nav] if nav else []) + [[InlineKeyboardButton('🔄 بروزرسانی', callback_data=f'unknown:{chat}')],[InlineKeyboardButton('⬅️ بازگشت', callback_data=f'db:{chat}')]]
                await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup(buttons), disable_web_page_preview=True)
            except httpx.HTTPStatusError as err:
                await q.edit_message_text(f'❌ API آپلودر خطای HTTP {err.response.status_code} داد.', reply_markup=back_db)
            except httpx.RequestError:
                await q.edit_message_text('❌ ارتباط با API آپلودر برقرار نشد.', reply_markup=back_db)
            except Exception:
                log.exception('Unknown files listing failed')
                await q.edit_message_text('❌ دریافت لیست کامل ممکن نشد؛ گزارش سرور را بررسی کنید.', reply_markup=back_db)
            return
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
        if action in ('askscan', 'askrescan', 'askrestore'):
            text = '⚠️ کپشن فایل‌های این کانال واقعاً تغییر می‌کند. تأیید می‌کنید؟' if action in ('askscan', 'askrescan') else '⚠️ همگام‌سازی متوقف و کپشن‌های ثبت‌شده بازگردانده می‌شوند. تأیید می‌کنید؟'
            dest = 'scan' if action in ('askscan', 'askrescan') else 'restore'
            await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton('✅ تأیید', callback_data=f'{dest}:{chat}'), InlineKeyboardButton('❌ انصراف', callback_data=f'db:{chat}')]])); return
        if action in ('progress', 'progressid'):
            job = (selected_job[0], selected_job[2], selected_job[3], selected_job[4]) if selected_job else service.journal.active_job(chat) or service.journal.latest_job(chat)
            if not job:
                await q.edit_message_text('عملیاتی برای این دیتابیس ثبت نشده است.', reply_markup=back_db); return
            job_id, kind, status, error = job
            summary = service.journal.job_summary(job_id)
            completed = summary['total'] - summary['pending']
            percent = completed * 100 // summary['total'] if summary['total'] else 100
            status_names = {'running':'در حال اجرا', 'queued':'در صف', 'paused':'متوقف / نیازمند ادامه', 'suspended':'متوقف و محفوظ', 'completed':'پایان‌یافته', 'cancelled':'لغوشده'}
            reason = {'interrupted':'برنامه قطع یا متوقف شد', 'network_or_access':'خطای شبکه یا دسترسی؛ لاگ را ببینید', 'permission':'دسترسی ویرایش کانال کافی نیست', 'consecutive_errors':'چند خطای متوالی؛ شبکه و لاگ را بررسی کنید', 'owner':'توسط مالک'}.get(error, error or '—')
            kind_label = {'scan':'همگام‌سازی', 'restore':'بازگردانی', 'discover':'شناسایی فایل‌ها'}.get(kind, kind)
            lines = (f'📊 عملیات #{job_id} | {kind_label}\n'
                     f'وضعیت: {status_names.get(status, status)}\n'
                     f'پیشرفت: {completed} / {summary["total"]} ({percent}٪)\n'
                     f'باقی‌مانده: {summary["pending"]} | ناموفق: {summary["failed"]}\n'
                     f'دلیل توقف: {reason}\n\n' + result_text(summary['counts']))
            buttons = [[InlineKeyboardButton('🔄 بروزرسانی پیشرفت', callback_data=f'progress:{chat}')]]
            if status in ('running','queued'):
                buttons.append([InlineKeyboardButton('⏸ توقف موقت', style='primary', callback_data=f'stop:{chat}')])
            if status == 'paused':
                buttons.append([InlineKeyboardButton('▶️ ادامه بررسی' if kind == 'discover' else '▶️ ادامه', callback_data=f'resume:{chat}'), InlineKeyboardButton('❌ لغو عملیات', callback_data=f'askcancel:{chat}')])
            if status == 'suspended':
                buttons.append([InlineKeyboardButton('▶️ ادامه بررسی', callback_data=f'resumeid:{job_id}'), InlineKeyboardButton('❌ لغو عملیات', callback_data=f'askcancelid:{job_id}')])
            if summary['failed']:
                buttons.append([InlineKeyboardButton('📄 گزارش خطاها', callback_data=(f'failuresid:{job_id}' if selected_job else f'failures:{chat}'))])
                if status in ('completed','cancelled'):
                    buttons.append([InlineKeyboardButton('🔁 تلاش مجدد خطاها', callback_data=f'askretry:{chat}')])
            suspended = service.journal.suspended_jobs(chat)
            if suspended:
                buttons.append([InlineKeyboardButton(f'📌 عملیات محفوظ ({len(suspended)})', style='primary', callback_data=f'saved:{chat}')])
            buttons.append([InlineKeyboardButton('⬅️ بازگشت', callback_data=f'db:{chat}')])
            await q.edit_message_text(lines, reply_markup=InlineKeyboardMarkup(buttons)); return
        if action in ('saved', 'savedprev', 'savednext'):
            saved = service.journal.suspended_jobs(chat)
            pages = context.user_data.setdefault('saved_pages', {})
            page = 0 if action == 'saved' else pages.get(chat, 0) + (-1 if action == 'savedprev' else 1)
            page = max(0, min(page, max(0, (len(saved)-1)//8)))
            pages[chat] = page
            labels = {'scan':'همگام‌سازی', 'restore':'بازگردانی', 'discover':'شناسایی فایل‌ها'}
            buttons = [[InlineKeyboardButton(f'📌 #{sid} | {labels.get(kind, kind)}', style='primary', callback_data=f'progressid:{sid}')] for sid, kind, _, _ in saved[page*8:page*8+8]]
            nav = []
            if page: nav.append(InlineKeyboardButton('⬅️ قبلی', callback_data=f'savedprev:{chat}'))
            if (page+1)*8 < len(saved): nav.append(InlineKeyboardButton('بعدی ➡️', callback_data=f'savednext:{chat}'))
            if nav: buttons.append(nav)
            buttons.append([InlineKeyboardButton('⬅️ پیشرفت', callback_data=f'progress:{chat}')])
            await q.edit_message_text(f'📌 عملیات محفوظ | صفحه {page+1}\nیکی را برای مشاهده و ادامه انتخاب کنید.' if saved else 'عملیات محفوظی وجود ندارد.', reply_markup=InlineKeyboardMarkup(buttons)); return
        if action in ('failures', 'failuresid'):
            job = (selected_job[0], selected_job[2], selected_job[3], selected_job[4]) if selected_job else service.journal.active_job(chat) or service.journal.latest_job(chat)
            if not job: await q.edit_message_text('گزارشی وجود ندارد.', reply_markup=back_db); return
            rows = service.journal.db.execute("SELECT msg,result FROM job_items WHERE job=? AND state='failed' ORDER BY msg", (job[0],)).fetchall()
            data = 'message_id,reason\n' + ''.join(f'{mid},{reason}\n' for mid, reason in rows)
            report = io.BytesIO(data.encode('utf-8')); report.name = f'popmeta-errors-{job[0]}.csv'
            await q.message.reply_document(document=report, caption=f'گزارش عملیات #{job[0]} — {len(rows)} خطا')
            return
        if action == 'stop':
            job = jobs.pause(chat)
            await q.edit_message_text('⏸ همگام‌سازی متوقف شد. اگر عملیاتی در حال اجراست، پس از پایان درخواست جاری متوقف می‌شود.', reply_markup=back_db); return
        if action == 'askcancelid':
            await q.edit_message_text('⚠️ لغو عملیات متوقف‌شده؟ پیشرفت باقی‌مانده از دست می‌رود اما تغییرات قبلی برگردانده نمی‌شوند.', reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton('✅ تأیید', callback_data=f'cancelid:{number}'), InlineKeyboardButton('❌ انصراف', callback_data=f'progressid:{number}')]])); return
        if action == 'cancelid':
            if selected_job[3] != 'suspended':
                await q.edit_message_text('این عملیات دیگر در حالت متوقف محفوظ نیست.', reply_markup=back_db); return
            service.journal.job_status(number, 'cancelled', 'owner')
            await q.edit_message_text('عملیات متوقف‌شده لغو شد؛ تغییرات قبلی باقی ماندند.', reply_markup=back_db); return
        if action in ('askcancel','askretry'):
            dest = 'canceljob' if action == 'askcancel' else 'retry'
            text = '⚠️ لغو عملیات؟ تغییرات انجام‌شده خودکار برگردانده نمی‌شوند.' if action == 'askcancel' else '⚠️ تلاش مجدد برای فایل‌های ناموفق؟ این کار ممکن است کپشن‌ها را ویرایش کند.'
            await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton('✅ تأیید', callback_data=f'{dest}:{chat}'), InlineKeyboardButton('❌ انصراف', callback_data=f'progress:{chat}')]])); return
        if action == 'canceljob':
            jobs.cancel(chat)
            await q.edit_message_text('عملیات لغو شد؛ تغییرات قبلی باقی مانده‌اند و با دکمه بازگردانی قابل بررسی هستند.', reply_markup=back_db); return
        if action == 'keep':
            pending = context.user_data.pop('pending_switch', None)
            active = service.journal.global_active_job()
            if pending and active and active[3] == 'paused':
                try:
                    await jobs.resume(active[1])
                    await q.edit_message_text('▶️ عملیات قبلی ادامه یافت.', reply_markup=back_db)
                except Exception:
                    log.exception('Could not resume existing job')
                    await q.edit_message_text('⚠️ ادامه عملیات قبلی ممکن نشد؛ وضعیت دسترسی و پیشرفت آن را بررسی کنید.', reply_markup=back_db)
            else:
                await q.edit_message_text('✅ عملیات فعلی بدون تغییر ادامه می‌یابد.', reply_markup=back_db)
            return
        switch = action == 'switch'
        if switch:
            pending = context.user_data.pop('pending_switch', None)
            if not pending or pending[1] != chat:
                await q.edit_message_text('درخواست منقضی شده است؛ دوباره تلاش کنید.', reply_markup=back_db); return
            action, _, target_job, expected = pending
            active = service.journal.global_active_job()
            if active and active[0] != expected:
                await q.edit_message_text('⚠️ عملیات جاری تغییر کرده است؛ دوباره درخواست بدهید.', reply_markup=back_db); return
            if not active and jobs.preparing:
                preparing_chat = next(iter(jobs.preparing))
                jobs.pause(preparing_chat)
                await q.edit_message_text('⏳ در حال توقف آماده‌سازی عملیات قبلی.')
                for _ in range(100):
                    if not jobs.preparing: break
                    await asyncio.sleep(.1)
                if jobs.preparing:
                    await reply_panel('⚠️ آماده‌سازی قبلی هنوز متوقف نشده؛ کمی بعد دوباره تلاش کنید.', reply_markup=back_db); return
            if active:
                await q.edit_message_text('⏳ در حال توقف عملیات قبلی؛ درخواست جاری ممکن است چند لحظه طول بکشد.')
                try:
                    await jobs.suspend_for_switch(active[1])
                except Exception:
                    log.exception('Could not stop prior operation')
                    await reply_panel('⚠️ عملیات قبلی هنوز در حال توقف است؛ پیشرفت آن محفوظ است. پس از چند لحظه دوباره درخواست بدهید.', reply_markup=back_db); return
        else:
            target_job = selected_job[0] if selected_job else None
        if action in ('scan', 'restore', 'resume', 'resumeid', 'retry', 'discover'):
            if action == 'discover':
                saved = context.user_data.get('discovery_limit')
                if not saved or saved[0] != chat:
                    await q.edit_message_text('❌ محدوده بررسی منقضی شده است؛ ابتدا آیدی آخر را دوباره بفرستید.', reply_markup=back_db); return
            active = service.journal.global_active_job()
            # Resume is allowed only for the paused job it explicitly refers to.
            same_paused = bool(action == 'resume' and active and active[1] == chat and active[3] == 'paused')
            if active and not same_paused:
                context.user_data['pending_switch'] = (action, chat, target_job, active[0])
                await q.edit_message_text(f'⚠️ عملیات سنگین #{active[0]} در دیتابیس {active[1]} در جریان یا متوقف است. برای شروع کار جدید باید آن را متوقف کنیم؛ پیشرفت و تغییرات تا اینجا حفظ می‌شود و بعداً از «پیشرفت» قابل ادامه است. کدام را انتخاب می‌کنید؟', reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton('⏸ توقف و شروع کار جدید', style='primary', callback_data=f'switch:{chat}')], [InlineKeyboardButton('▶️ ادامه عملیات فعلی', callback_data=f'keep:{chat}')]])); return
            if jobs.preparing:
                context.user_data['pending_switch'] = (action, chat, target_job, None)
                await q.edit_message_text('⏳ عملیات دیگری در حال آماده‌سازی است. می‌خواهید آن را متوقف کنیم و کار جدید را شروع کنیم؟', reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton('⏸ توقف و شروع کار جدید', style='primary', callback_data=f'switch:{chat}')], [InlineKeyboardButton('▶️ ادامه عملیات فعلی', callback_data=f'keep:{chat}')]])); return
            if action in ('scan','resume','resumeid','retry','discover'):
                problem = await check_channel(context.bot, chat)
                if problem:
                    await q.edit_message_text(problem, reply_markup=back_db); return
            await q.edit_message_text('⏳ در حال آماده‌سازی عملیات؛ لطفاً صبر کنید.')
            try:
                if action in ('scan','restore'):
                    job_id = await jobs.create(chat, action)
                elif action == 'discover':
                    job_id = await jobs.create(chat, 'discover', discovery_end=saved[1])
                    context.user_data.pop('discovery_limit', None)
                elif action == 'resume':
                    await jobs.resume(chat)
                    job_id = service.journal.active_job(chat)[0]
                elif action == 'resumeid':
                    await jobs.resume_suspended(chat, target_job)
                    job_id = target_job
                else:
                    job_id = await jobs.retry(chat)
                keyboard = InlineKeyboardMarkup([[InlineKeyboardButton('📊 مشاهده پیشرفت', callback_data=f'progress:{chat}')], [InlineKeyboardButton('⬅️ بازگشت', callback_data=f'db:{chat}')]])
                await reply_panel(f'✅ عملیات #{job_id} آغاز شد. پیشرفت در دیتابیس محلی ذخیره می‌شود.', reply_markup=keyboard)
            except ChannelNotResolved:
                await reply_panel('⚠️ نشست ربات هنوز کانال را نمی‌شناسد؛ عضویت و دسترسی را بررسی کنید.', reply_markup=back_db)
            except (ChannelPrivateError, ChannelInvalidError):
                await reply_panel('❌ نشست ربات به این کانال دسترسی ندارد یا کانال نامعتبر است.', reply_markup=back_db)
            except FloodWaitError as err:
                await reply_panel(f'⏳ تلگرام درخواست‌ها را محدود کرد؛ پس از {err.seconds} ثانیه دوباره تلاش کنید.', reply_markup=back_db)
            except httpx.HTTPStatusError as err:
                reason = 'توکن API نامعتبر یا لغو شده است.' if err.response.status_code == 401 else f'API آپلودر خطای HTTP {err.response.status_code} داد.'
                await reply_panel('❌ ' + reason, reply_markup=back_db)
            except httpx.RequestError:
                await reply_panel('❌ ارتباط با API آپلودر برقرار نشد؛ شبکه و اجرای API را بررسی کنید.', reply_markup=back_db)
            except ValueError:
                await reply_panel('⚠️ عملیات دیگری فعال/متوقف است، هنوز در حال توقف است یا فایلی برای تلاش مجدد وجود ندارد. پیشرفت را بررسی کنید.', reply_markup=back_db)
            except Exception:
                log.exception('Operation preparation failed')
                await reply_panel('❌ آماده‌سازی کامل نشد؛ دسترسی کانال و گزارش سرور را بررسی کنید.', reply_markup=back_db)

    return menu, text_menu, callback
