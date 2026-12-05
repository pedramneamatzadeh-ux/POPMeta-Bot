"""Caption synchronization and reversible Telegram edits."""
import asyncio
import logging
import pickle
import time
import math
from telethon import TelegramClient
from telethon.tl.types import MessageMediaDocument
from telethon.errors import ChatAdminRequiredError, MessageAuthorRequiredError, MessageEditTimeExpiredError, FloodWaitError
from ..journal import Journal
from ..metadata import caption, index_records
from ..uploader import UploaderAPI

log = logging.getLogger(__name__)

class ChannelNotResolved(Exception):
    pass

class Service:
    def __init__(self, cfg, client=None, api=None, journal=None):
        self.cfg = cfg
        self.client = client or TelegramClient(cfg.session, cfg.api_id, cfg.api_hash, flood_sleep_threshold=0)
        self.api = api or UploaderAPI(cfg.api_url, cfg.api_token)
        self.journal = journal or Journal()
        self.locks = {}
        self.rate_lock = asyncio.Lock()
        self.cooldown_until = 0.0
    def lock(self, chat):
        return self.locks.setdefault(chat, asyncio.Lock())

    async def resolve_channel(self, chat):
        try:
            return await self.client.get_input_entity(chat)
        except ValueError as exc:
            raise ChannelNotResolved('Channel is not known to the bot MTProto session') from exc

    def note_flood(self, seconds):
        self.cooldown_until = max(self.cooldown_until, time.monotonic() + max(1, seconds))

    def cooldown_remaining(self):
        return max(0, math.ceil(self.cooldown_until - time.monotonic()))

    async def write_message(self, chat, mid, text, entities):
        # One global rate budget across scans, new files and restoration.
        async with self.rate_lock:
            remaining = self.cooldown_remaining()
            if remaining:
                raise FloodWaitError(request=None, capture=remaining)
            try:
                return await self.client.edit_message(chat, mid, text, formatting_entities=entities)
            except FloodWaitError as err:
                self.note_flood(err.seconds)
                raise
            finally:
                await asyncio.sleep(self.cfg.delay)

    async def edit(self, chat, message, meta, raise_flood=False):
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
            await self.write_message(chat, message.id, new, [])
            self.journal.complete(chat, message.id)
            return 'edited'
        except ChatAdminRequiredError:
            return 'permission'
        except MessageAuthorRequiredError:
            return 'not_authorized'
        except MessageEditTimeExpiredError:
            return 'expired'
        except FloodWaitError as err:
            if raise_flood: raise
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
                    await self.write_message(chat, mid, original, original_entities)
                    self.journal.delete(chat, mid)
                    counts['restored'] += 1
                except Exception:
                    log.exception('Restore failed %s/%s', chat, mid); counts['error'] += 1
            return counts

    async def sync_loop(self, jobs):
        # Do not start overlapping full rescans; large jobs must be reviewable.
        while True:
            await asyncio.sleep(self.cfg.interval)
            for (chat,) in self.journal.db.execute('SELECT chat FROM enabled').fetchall():
                if self.journal.global_active_job() or self.journal.db.execute("SELECT 1 FROM jobs WHERE status='suspended' LIMIT 1").fetchone() or jobs.preparing:
                    continue
                try:
                    await jobs.create(chat, 'scan')
                except ChannelNotResolved:
                    self.journal.set_enabled(chat, False)
                    log.warning('Channel %s is not known to the bot session; sync disabled', chat)
                except Exception:
                    log.exception('Unable to prepare sync for %s', chat)
