import asyncio
import logging
import pickle
import re

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes
from telethon import TelegramClient, events
from telethon.tl.types import MessageMediaDocument

from bot.config import Config
from bot.journal import Journal
from bot.metadata import caption, index_records
from bot.uploader import UploaderAPI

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
                    if mid not in metadata and self.journal.get(chat, mid):
                        counts['skipped'] += 1; continue
                    result = await self.edit(chat, msg, metadata.get(mid))
                    counts[result] += 1
            return counts

    async def observe(self, event):
        chat = event.chat_id
        if chat is None or not isinstance(event.message.media, MessageMediaDocument): return
        # Locking makes enable/restore and event registration atomic.
        async with self.lock(chat):
            if self.journal.enabled(chat): self.journal.observe(chat, event.message.id)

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

    async def menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not authorized(update): return
        try:
            channels = await service.api.channels()
            # Refresh server-side authorization list. Never trust a callback's chat ID alone.
            context.user_data['channels'] = {int(c['chat_id']): str(c.get('name') or 'دیتابیس') for c in channels if c.get('chat_id')}
            buttons = [[InlineKeyboardButton(f'{name} ({chat})', callback_data=f'db:{chat}')] for chat, name in context.user_data['channels'].items()]
            await update.effective_message.reply_text('دیتابیس را انتخاب کنید:' if buttons else 'کانالی در API ثبت نشده است.', reply_markup=InlineKeyboardMarkup(buttons))
        except Exception:
            log.exception('Could not read channels')
            await update.effective_message.reply_text('دریافت کانال‌ها از API ناموفق بود؛ تنظیمات و گزارش سرور را بررسی کنید.')

    async def callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
        q = update.callback_query
        if not authorized(update): await q.answer('دسترسی ندارید', show_alert=True); return
        try:
            action, raw = q.data.split(':', 1)
            chat = int(raw)
            name = context.user_data.get('channels', {})[chat]
        except (ValueError, AttributeError, KeyError):
            await q.answer('درخواست منقضی یا نامعتبر؛ /start', show_alert=True); return
        await q.answer()
        if action == 'db':
            enabled = service.journal.enabled(chat)
            await q.edit_message_text(f'{name}\nهمگام‌سازی: {"روشن" if enabled else "خاموش"}\nفایل‌های قدیمی ثبت‌شده در آپلودر و فایل‌های جدید مشاهده‌شده پردازش می‌شوند. قبل از شروع نسخه پشتیبان تهیه کنید.', reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton('🔎 شروع و همگام‌سازی', callback_data=f'askscan:{chat}')],
                [InlineKeyboardButton('↩️ بازگردانی تغییرات', callback_data=f'askrestore:{chat}')],
                [InlineKeyboardButton('⏸ توقف همگام‌سازی', callback_data=f'stop:{chat}')]]))
        elif action in ('askscan', 'askrestore'):
            text = 'کپشن فایل‌های این کانال واقعاً تغییر می‌کند. تأیید می‌کنید؟' if action == 'askscan' else 'همگام‌سازی متوقف و کپشن‌های ثبت‌شده بازگردانده می‌شوند. تأیید می‌کنید؟'
            dest = 'scan' if action == 'askscan' else 'restore'
            await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton('✅ تأیید', callback_data=f'{dest}:{chat}'), InlineKeyboardButton('❌ انصراف', callback_data=f'db:{chat}')]]))
        elif action == 'stop':
            async with service.lock(chat): service.journal.set_enabled(chat, False)
            await q.edit_message_text('همگام‌سازی متوقف شد. /start')
        elif action in ('scan', 'restore'):
            await q.edit_message_text('عملیات شروع شد؛ منتظر بمانید.')
            try:
                result = await (service.scan(chat, enable=True) if action == 'scan' else service.restore(chat))
                await q.message.reply_text(f'نتیجه: {result}\n/start')
            except ChannelNotResolved:
                await q.message.reply_text('کانال هنوز در نشست ربات شناخته نشده است. ربات را با دسترسی ویرایش به کانال اضافه کنید، در حالی که برنامه روشن است یک پیام جدید در کانال بفرستید و دوباره تلاش کنید. اگر حل نشد، ربات را از کانال حذف و هنگام روشن بودن برنامه دوباره مدیر کنید. همگام‌سازی را در /start بررسی کنید.')
            except Exception:
                log.exception('Operation failed')
                await q.message.reply_text('عملیات کامل نشد؛ گزارش سرور را بررسی کنید. وضعیت همگام‌سازی را در /start بررسی کنید.')

    app = Application.builder().token(cfg.token).build()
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
