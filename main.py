import asyncio
import logging
import pickle
import re

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest, Forbidden, NetworkError
import httpx
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes
from telethon import TelegramClient, events
from telethon.tl.types import MessageMediaDocument
from telethon.errors import (ChatAdminRequiredError, MessageAuthorRequiredError,
                             MessageEditTimeExpiredError, FloodWaitError,
                             ChannelPrivateError, ChannelInvalidError)

from bot.config import Config
from bot.journal import Journal
from bot.metadata import caption, index_records
from bot.uploader import UploaderAPI
from bot.panel import check_channel, result_text

class SafeFormatter(logging.Formatter):
    """Never print Telegram bot credentials, including inside tracebacks."""
    def format(self, record):
        text = super().format(record)
        return re.sub(r'(?i)(/bot)\d+:[A-Za-z0-9_-]+', r'\1[REDACTED]', text)


def configure_logging():
    handler = logging.StreamHandler()
    handler.setFormatter(SafeFormatter('%(levelname)s:%(name)s:%(message)s'))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    # HTTPX INFO logs include the full Bot API URL, which contains the token.
    logging.getLogger('httpx').setLevel(logging.WARNING)
    logging.getLogger('httpcore').setLevel(logging.WARNING)

configure_logging()
log = logging.getLogger(__name__)

class ChannelNotResolved(Exception):
    pass

class Service:
    def __init__(self, cfg, client=None, api=None, journal=None):
        self.cfg = cfg
        self.client = client or TelegramClient(cfg.session, cfg.api_id, cfg.api_hash)
        self.api = api or UploaderAPI(cfg.api_url, cfg.api_token)
        self.journal = journal or Journal()
        self.locks = {}
    def lock(self, chat):
        return self.locks.setdefault(chat, asyncio.Lock())

    async def resolve_channel(self, chat):
        try:
            return await self.client.get_input_entity(chat)
        except ValueError as exc:
            raise ChannelNotResolved('Channel is not known to the bot MTProto session') from exc

    async def edit(self, chat, message, meta):
        if not isinstance(message.media, MessageMediaDocument): return 'skipped'
        new = caption(message.id, meta)
        if len(new.encode('utf-16-le')) // 2 > 1024: return 'error'
        old = message.message or ''
        entry = self.journal.get(chat, message.id)
        if entry:
            original, original_entities, last, pending = entry
            is_original = old == original and (message.entities or []) == pickle.loads(original_entities)
            is_generated = old in (last, pending) and not message.entities
            if not (is_original or is_generated): return 'conflict'
        if old == new and not message.entities: return 'skipped'
        self.journal.prepare(chat, message.id, old, pickle.dumps(message.entities or []), new)
        try:
            await self.client.edit_message(chat, message.id, new, formatting_entities=[])
            self.journal.complete(chat, message.id)
            await asyncio.sleep(self.cfg.delay)
            return 'edited'
        except ChatAdminRequiredError:
            return 'permission'
        except MessageAuthorRequiredError:
            return 'not_authorized'
        except MessageEditTimeExpiredError:
            return 'expired'
        except FloodWaitError as err:
            log.warning('Telegram rate limit: wait %s seconds', err.seconds)
            return 'rate_limited'
        except Exception:
            log.exception('Edit failed %s/%s', chat, message.id)
            return 'error'

    async def scan(self, chat, enable=False):
        async with self.lock(chat):
            # Never mutate based on an incomplete, unauthenticated or invalid API response.
            records = await self.api.uploads(chat)
            metadata, conflicts = index_records(records, chat)
            # Resolve before enabling, so a failed initial scan cannot start background edits.
            await self.resolve_channel(chat)
            if enable: self.journal.set_enabled(chat, True)
            # Only known message IDs can be read by bot MTProto; historical unknowns cannot be discovered.
            ids = sorted(set(metadata) | set(self.journal.observed(chat)))
            counts = {'edited': 0, 'skipped': 0, 'conflict': len(conflicts), 'error': 0}
            for start in range(0, len(ids), 100):
                batch = [x for x in ids[start:start+100] if x not in conflicts]
                if not batch: continue
                messages = await self.client.get_messages(chat, ids=batch)
                for mid, msg in zip(batch, messages):
                    if msg is None:
                        counts['error'] += 1; continue
                    # Do not blank an already enriched caption when a record is removed/inactive.
                    entry = self.journal.get(chat, mid)
                    if mid not in metadata and entry:
                        # Preserve enriched captions on deletion, but retry a failed
                        # placeholder edit (the journal records its pending target).
                        placeholder = caption(mid)
                        if placeholder not in (entry[2], entry[3]):
                            counts['skipped'] += 1; continue
                    result = await self.edit(chat, msg, metadata.get(mid))
                    counts[result] = counts.get(result, 0) + 1
            return counts

    async def observe(self, event):
        chat = event.chat_id
        if chat is None or not isinstance(event.message.media, MessageMediaDocument): return
        # Locking makes enable/restore and event registration atomic.
        async with self.lock(chat):
            if self.journal.enabled(chat):
                self.journal.observe(chat, event.message.id)
                # New files get a placeholder immediately, independent of API availability.
                # A later full sync will enrich it if uploader metadata appears.
                if not self.journal.get(chat, event.message.id):
                    result = await self.edit(chat, event.message, None)
                    if result not in ('edited', 'skipped'):
                        log.warning('Could not add placeholder to new file %s/%s; sync will retry', chat, event.message.id)

    async def restore(self, chat):
        async with self.lock(chat):
            self.journal.set_enabled(chat, False)
            counts = {'restored': 0, 'conflict': 0, 'error': 0}
            for mid, original, entities, last, pending in self.journal.entries(chat):
                try:
                    msg = await self.client.get_messages(chat, ids=mid)
                    if not msg: counts['error'] += 1; continue
                    current, original_entities = msg.message or '', pickle.loads(entities)
                    if current == original and (msg.entities or []) == original_entities:
                        self.journal.delete(chat, mid); counts['restored'] += 1; continue
                    if current not in (last, pending) or msg.entities:
                        counts['conflict'] += 1; continue
                    await self.client.edit_message(chat, mid, original, formatting_entities=original_entities)
                    self.journal.delete(chat, mid)
                    counts['restored'] += 1
                    await asyncio.sleep(self.cfg.delay)
                except Exception:
                    log.exception('Restore failed %s/%s', chat, mid); counts['error'] += 1
            return counts

    async def sync_loop(self):
        while True:
            await asyncio.sleep(self.cfg.interval)
            for (chat,) in self.journal.db.execute('SELECT chat FROM enabled').fetchall():
                try:
                    result = await self.scan(chat)
                    log.info('Sync %s: %s', chat, result)
                except ChannelNotResolved:
                    self.journal.set_enabled(chat, False)
                    log.warning('Channel %s is not known to the bot session; sync disabled', chat)
                except Exception:
                    log.exception('Sync failed for %s', chat)

async def main():
    cfg = Config()
    service = Service(cfg)
    await service.client.start(bot_token=cfg.token)
    me = await service.client.get_me()
    if not me.bot: raise RuntimeError('BOT_SESSION must be authenticated as the bot; remove old user session path')
    service.client.add_event_handler(service.observe, events.NewMessage())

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

    async def menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if authorized(update): await home(update.effective_message)

    async def callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
        q = update.callback_query
        if not authorized(update): await q.answer('دسترسی ندارید', show_alert=True); return
        try:
            action, raw = q.data.split(':', 1)
            number = int(raw)
        except (ValueError, AttributeError):
            await q.answer('درخواست نامعتبر', show_alert=True); return
        await q.answer()
        back_home = InlineKeyboardMarkup([[InlineKeyboardButton('🏠 پنل اصلی', callback_data='home:0')]])
        if action == 'home':
            await home(q.message, edit=True); return
        if action == 'help':
            await q.edit_message_text('فایل‌های جدید کانال فعال فوراً کپشن اولیه می‌گیرند؛ مشخصات بعداً از آپلودر تکمیل می‌شود. فایل‌های قدیمی بدون آیدی ثبت‌شده قابل کشف نیستند. قبل از عملیات از journal پشتیبان بگیرید.\n\nبازگردانی فقط تغییرات ثبت‌شده این ربات را پوشش می‌دهد.', reply_markup=back_home); return
        if action in ('list', 'api'):
            try:
                channels = await service.api.channels()
                if action == 'api':
                    await q.edit_message_text(f'✅ API آپلودر متصل است.\nتعداد دیتابیس‌ها: {len(channels)}', reply_markup=back_home); return
                context.user_data['channels'] = {int(c['chat_id']): str(c.get('name') or 'دیتابیس') for c in channels if c.get('chat_id')}
                entries = list(context.user_data['channels'].items())
                page = max(0, min(number, max(0, (len(entries)-1)//8)))
                buttons = [[InlineKeyboardButton(f'{"🟢" if service.journal.enabled(chat) else "⚪️"} {name}', callback_data=f'db:{chat}')] for chat, name in entries[page*8:page*8+8]]
                nav = []
                if page: nav.append(InlineKeyboardButton('⬅️ قبلی', callback_data=f'list:{page-1}'))
                if (page+1)*8 < len(entries): nav.append(InlineKeyboardButton('بعدی ➡️', callback_data=f'list:{page+1}'))
                if nav: buttons.append(nav)
                buttons.append([InlineKeyboardButton('🔄 بروزرسانی', callback_data=f'list:{page}'), InlineKeyboardButton('🏠 پنل اصلی', callback_data='home:0')])
                await q.edit_message_text(f'🗄 دیتابیس‌ها | صفحه {page+1}\n🟢 فعال  ⚪️ متوقف' if entries else 'هیچ دیتابیسی در API تعریف نشده است.', reply_markup=InlineKeyboardMarkup(buttons))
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
            await q.message.reply_text('فهرست منقضی شده است؛ /start را بزنید.'); return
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
                await q.message.reply_text('📋 نتیجه عملیات:\n' + result_text(result), reply_markup=back_db)
            except ChannelNotResolved:
                await q.message.reply_text('⚠️ نشست ربات هنوز کانال را نمی‌شناسد. از صفحه دیتابیس «بررسی دسترسی کانال» را بزنید و در زمان روشن بودن برنامه یک پیام در کانال بفرستید.', reply_markup=back_db)
            except (ChannelPrivateError, ChannelInvalidError):
                await q.message.reply_text('❌ نشست ربات به این کانال دسترسی ندارد یا کانال نامعتبر است؛ عضویت و مدیر بودن ربات را بررسی کنید.', reply_markup=back_db)
            except FloodWaitError as err:
                await q.message.reply_text(f'⏳ تلگرام درخواست‌ها را محدود کرد؛ پس از {err.seconds} ثانیه دوباره تلاش کنید.', reply_markup=back_db)
            except httpx.HTTPStatusError as err:
                reason = 'توکن API نامعتبر یا لغو شده است.' if err.response.status_code == 401 else f'API آپلودر خطای HTTP {err.response.status_code} داد.'
                await q.message.reply_text('❌ ' + reason, reply_markup=back_db)
            except httpx.RequestError:
                await q.message.reply_text('❌ ارتباط با API آپلودر برقرار نشد؛ شبکه و اجرای API را بررسی کنید.', reply_markup=back_db)
            except Exception:
                log.exception('Operation failed')
                await q.message.reply_text('❌ عملیات کامل نشد؛ دسترسی کانال و گزارش سرور را بررسی کنید. وضعیت همگام‌سازی را در پنل ببینید.', reply_markup=back_db)

    app = Application.builder().token(cfg.token).concurrent_updates(16).build()
    app.add_handler(CommandHandler('start', menu))
    app.add_handler(CallbackQueryHandler(callback))
    await app.initialize(); await app.start(); await app.updater.start_polling()
    task = asyncio.create_task(service.sync_loop())
    try:
        await asyncio.Event().wait()
    finally:
        task.cancel()
        await app.updater.stop(); await app.stop(); await app.shutdown(); await service.client.disconnect(); await service.api.close()

if __name__ == '__main__':
    try: asyncio.run(main())
    except KeyboardInterrupt: pass
