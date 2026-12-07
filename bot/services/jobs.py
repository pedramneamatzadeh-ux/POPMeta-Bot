"""Durable, owner-controlled bulk operations; snapshots and per-file checkpoints."""
import asyncio
import json
import logging
import pickle
import time
from telethon.errors import FloodWaitError
from telethon.tl.types import MessageMediaDocument
from ..metadata import caption, index_records
from ..formatting import matches_generated, is_known_placeholder

log = logging.getLogger(__name__)

class Jobs:
    def __init__(self, service):
        self.service = service
        self.journal = service.journal
        self.tasks = {}
        self.preparing = set()
        self.generation = {}
        self.journal.init_jobs()

    async def create(self, chat, kind, discovery_end=None):
        if kind not in ('scan', 'restore', 'discover'): raise ValueError('invalid job kind')
        if kind == 'discover' and (not isinstance(discovery_end, int) or not 1 <= discovery_end <= 2147483647):
            raise ValueError('invalid discovery limit')
        if self.preparing or self.journal.global_active_job(): raise ValueError('active job exists')
        self.preparing.add(chat)
        generation = self.generation.get(chat, 0)
        try:
            async with self.service.lock(chat):
                if self.journal.global_active_job(): raise ValueError('active job exists')
                await self.service.resolve_channel(chat)
                if kind == 'scan':
                    records = await self.service.api.uploads(chat)
                    metadata, conflicts = index_records(records, chat)
                    ids = sorted(set(metadata) | set(self.journal.observed(chat)) | conflicts)
                    items = [(mid, json.dumps(metadata[mid], ensure_ascii=False) if mid in metadata else None,
                              'failed' if mid in conflicts else 'pending', 'conflict' if mid in conflicts else None) for mid in ids]
                elif kind == 'restore':
                    # Stop updates before taking the snapshot so new changes cannot race restore.
                    self.journal.set_enabled(chat, False)
                    items = [(mid, None, 'pending', None) for mid, *_ in self.journal.entries(chat)]
                else:
                    self.journal.set_enabled(chat, False)
                    items = []
                if generation != self.generation.get(chat, 0):
                    raise ValueError('operation stopped during preparation')
                job_id = self.journal.create_job(chat, kind, items, discovery_end if kind == 'discover' else None)
                if kind == 'scan': self.journal.set_enabled(chat, True)
            self.launch(job_id)
            return job_id
        finally:
            self.preparing.discard(chat)

    def launch(self, job_id):
        job = self.journal.job(job_id)
        if not job or job[3] not in ('queued', 'paused'): raise ValueError('job cannot be started')
        if job_id in self.tasks and not self.tasks[job_id].done(): raise ValueError('job is still stopping')
        self.journal.job_status(job_id, 'running')
        task = asyncio.create_task(self.run(job_id))
        self.tasks[job_id] = task
        def forget(done):
            if self.tasks.get(job_id) is done: self.tasks.pop(job_id, None)
        task.add_done_callback(forget)

    def pause(self, chat):
        self.generation[chat] = self.generation.get(chat, 0) + 1
        self.journal.set_enabled(chat, False)
        job = self.journal.active_job(chat)
        if job and job[2] in ('queued','running'):
            self.journal.job_status(job[0], 'paused', 'owner')
        return job

    def cancel(self, chat):
        self.generation[chat] = self.generation.get(chat, 0) + 1
        self.journal.set_enabled(chat, False)
        job = self.journal.active_job(chat)
        if job: self.journal.job_status(job[0], 'cancelled', 'owner')
        return job

    async def suspend_for_switch(self, chat):
        job = self.pause(chat)
        if not job:
            return None
        task = self.tasks.get(job[0])
        if task and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=10)
            except asyncio.TimeoutError:
                raise ValueError('previous job is still stopping')
        current = self.journal.job(job[0])
        if not current or current[3] != 'paused': raise ValueError('job no longer paused')
        self.journal.job_status(job[0], 'suspended', 'owner')
        return job[0]

    async def resume_suspended(self, chat, job_id):
        job = self.journal.job(job_id)
        if not job or job[1] != chat or job[3] != 'suspended' or self.journal.global_active_job():
            raise ValueError('job cannot be resumed')
        self.journal.job_status(job_id, 'paused', 'owner')
        try:
            await self.resume(chat)
        except BaseException:
            if self.journal.job(job_id)[3] == 'paused':
                self.journal.job_status(job_id, 'suspended', 'owner')
            raise

    async def discover_batch(self, job_id, chat):
        state = self.journal.discovery_progress(job_id)
        if not state: raise RuntimeError('missing discovery cursor')
        next_id, end, _ = state
        if next_id > end:
            self.journal.job_status(job_id, 'completed')
            return False
        remaining = self.service.cooldown_remaining()
        if remaining and not await self.wait_flood(job_id, remaining): return False
        last = min(end, next_id + 49)
        try:
            messages = await self.service.client.get_messages(chat, ids=list(range(next_id,last+1)))
        except FloodWaitError as err:
            await self.wait_flood(job_id, err.seconds)
            return True
        if len(messages) != last-next_id+1:
            raise RuntimeError('Telegram returned an incomplete discovery batch')
        if any(msg is not None and getattr(msg, 'id', None) != mid
               for mid, msg in zip(range(next_id, last+1), messages)):
            raise RuntimeError('Telegram returned misaligned discovery messages')
        found = [mid for mid,msg in zip(range(next_id,last+1),messages)
                 if msg is not None and isinstance(msg.media, MessageMediaDocument)]
        # Persist the whole successful batch even if the owner paused while it was in flight.
        self.journal.record_discovery(job_id,chat,last+1,found)
        # Bound reads, including empty ranges; pause remains responsive during the wait.
        for _ in range(max(1, int(self.service.cfg.delay))):
            if self.journal.job(job_id)[3] != 'running': break
            await asyncio.sleep(1)
        return True

    async def refresh_scan(self, job_id, chat):
        # Refresh pending targets on resume and periodically during long runs.
        records = await self.service.api.uploads(chat)
        metadata, conflicts = index_records(records, chat)
        observed = set(self.journal.observed(chat))
        rows = self.journal.db.execute("SELECT msg FROM job_items WHERE job=? AND state='pending'", (job_id,)).fetchall()
        with self.journal.db:
            for (mid,) in rows:
                if mid in conflicts:
                    self.journal.db.execute("UPDATE job_items SET state='failed',result='conflict' WHERE job=? AND msg=?", (job_id,mid))
                elif mid not in metadata and mid not in observed:
                    self.journal.db.execute("UPDATE job_items SET state='done',result='skipped' WHERE job=? AND msg=?", (job_id,mid))
                else:
                    raw = json.dumps(metadata[mid], ensure_ascii=False) if mid in metadata else None
                    self.journal.db.execute('UPDATE job_items SET meta=? WHERE job=? AND msg=?', (raw,job_id,mid))
            for mid, meta in metadata.items():
                self.journal.db.execute("INSERT OR IGNORE INTO job_items(job,msg,meta,state) VALUES (?,?,?,'pending')", (job_id,mid,json.dumps(meta,ensure_ascii=False)))

    async def resume(self, chat):
        if self.preparing: raise ValueError('job is preparing')
        self.preparing.add(chat)
        generation = self.generation.get(chat, 0)
        try:
            job = self.journal.active_job(chat)
            if not job or job[2] != 'paused': raise ValueError('no paused job')
            if self.journal.global_active_job(except_id=job[0]): raise ValueError('another job is active')
            if job[0] in self.tasks and not self.tasks[job[0]].done(): raise ValueError('job is still stopping')
            await self.service.resolve_channel(chat)
            if job[1] == 'scan': await self.refresh_scan(job[0], chat)
            if generation != self.generation.get(chat, 0) or self.journal.job(job[0])[3] != 'paused':
                raise ValueError('operation stopped during preparation')
            if job[1] == 'scan': self.journal.set_enabled(chat, True)
            self.launch(job[0])
        finally:
            self.preparing.discard(chat)

    async def retry(self, chat):
        if self.preparing or self.journal.global_active_job(): raise ValueError('active job exists')
        self.preparing.add(chat)
        generation = self.generation.get(chat, 0)
        try:
            previous = self.journal.latest_job(chat)
            if not previous or previous[2] not in ('completed', 'cancelled'): raise ValueError('no finished job')
            failures = self.journal.db.execute("SELECT msg,meta FROM job_items WHERE job=? AND state='failed' ORDER BY msg", (previous[0],)).fetchall()
            if not failures: raise ValueError('no failed items')
            await self.service.resolve_channel(chat)
            if previous[1] == 'scan':
                # Rebuild current metadata; conflicting records remain excluded.
                records = await self.service.api.uploads(chat)
                metadata, conflicts = index_records(records, chat)
                observed = set(self.journal.observed(chat))
                items = [(mid, json.dumps(metadata[mid], ensure_ascii=False) if mid in metadata else None,
                          'failed' if mid in conflicts else 'pending', 'conflict' if mid in conflicts else None)
                         for mid, _ in failures if mid in metadata or mid in conflicts or mid in observed]
            else:
                items = [(mid, None, 'pending', None) for mid,_ in failures if self.journal.get(chat,mid)]
            if not items: raise ValueError('no eligible failed items')
            if generation != self.generation.get(chat, 0): raise ValueError('operation stopped during preparation')
            job_id = self.journal.create_job(chat, previous[1], items)
            if previous[1] == 'scan': self.journal.set_enabled(chat, True)
            self.launch(job_id)
            return job_id

        finally:
            self.preparing.discard(chat)

    async def wait_flood(self, job_id, seconds):
        # Share Telegram's cooldown across all jobs and new-file edits.
        self.service.note_flood(seconds)
        while self.service.cooldown_remaining() > 0:
            if self.journal.job(job_id)[3] != 'running': return False
            await asyncio.sleep(min(1, self.service.cooldown_remaining()))
        return self.journal.job(job_id)[3] == 'running'

    async def restore_one(self, chat, mid, msg):
        entry = self.journal.get(chat, mid)
        if not entry: return 'restored'
        if not msg: return 'error'
        original, entities, last, pending = entry
        current, original_entities = msg.message or '', pickle.loads(entities)
        if current == original and (msg.entities or []) == original_entities:
            self.journal.delete(chat, mid); return 'restored'
        if not any(matches_generated(current, msg.entities, candidate, mid) for candidate in (last, pending)): return 'conflict'
        try:
            await self.service.write_message(chat, mid, original, original_entities)
            self.journal.delete(chat, mid)
            return 'restored'
        except FloodWaitError: raise
        except Exception:
            log.exception('Restore failed %s/%s', chat, mid)
            return 'error'

    async def run(self, job_id):
        try:
            consecutive_errors = 0
            next_refresh = time.monotonic() + self.service.cfg.interval
            while self.journal.job(job_id)[3] == 'running':
                job = self.journal.job(job_id)
                _, chat, kind, _, _ = job
                remaining = self.service.cooldown_remaining()
                if remaining and not await self.wait_flood(job_id, remaining): return
                if kind == 'discover':
                    if not await self.discover_batch(job_id, chat): return
                    continue
                if kind == 'scan' and time.monotonic() >= next_refresh:
                    await self.refresh_scan(job_id, chat)
                    next_refresh = time.monotonic() + self.service.cfg.interval
                    if self.journal.job(job_id)[3] != 'running': return
                batch = self.journal.pending_items(job_id)
                if not batch:
                    self.journal.job_status(job_id, 'completed')
                    if kind == 'scan' and self.journal.job_summary(job_id)['failed']:
                        log.warning('Automatic sync for %s completed with failed items; see job %s', chat, job_id)
                    return
                try:
                    messages = await self.service.client.get_messages(chat, ids=[mid for mid,_ in batch])
                except FloodWaitError as err:
                    if not await self.wait_flood(job_id, err.seconds): return
                    continue
                if len(messages) != len(batch): raise RuntimeError('Telegram returned an incomplete batch')
                if any(msg is not None and getattr(msg, 'id', None) != mid for (mid, _), msg in zip(batch, messages)):
                    raise RuntimeError('Telegram returned misaligned messages')
                for (mid, raw), msg in zip(batch, messages):
                    if self.journal.job(job_id)[3] != 'running': return
                    remaining = self.service.cooldown_remaining()
                    if remaining and not await self.wait_flood(job_id, remaining): return
                    async with self.service.lock(chat):
                        if self.journal.job(job_id)[3] != 'running': return
                        try:
                            meta = json.loads(raw) if raw else None
                            entry = self.journal.get(chat, mid)
                            if not msg:
                                result = 'error'
                            elif kind == 'scan' and meta is None and entry and not is_known_placeholder(mid, entry[2], entry[3]):
                                result = 'skipped'
                            elif kind == 'scan' and not (entry and entry[3] is not None) and matches_generated(getattr(msg, 'message', None) or '', getattr(msg, 'entities', None), caption(mid, meta), mid):
                                result = 'skipped'
                            else:
                                # Batch data may be almost a minute old. Refetch just
                                # before a mutation to reduce stale-caption overwrites.
                                fresh = await self.service.client.get_messages(chat, ids=[mid])
                                if len(fresh) != 1 or (fresh[0] is not None and getattr(fresh[0], 'id', None) != mid):
                                    raise RuntimeError('Telegram returned an incomplete or misaligned message')
                                if not fresh[0]:
                                    result = 'error'
                                elif kind == 'restore':
                                    result = await self.restore_one(chat, mid, fresh[0])
                                else:
                                    result = await self.service.edit(chat, fresh[0], meta, raise_flood=True)
                        except FloodWaitError as err:
                            # Keep item pending. Refetch the batch before retrying; request outcome can be uncertain.
                            flood_seconds = err.seconds
                            result = None
                        if result is not None:
                            self.journal.finish_item(job_id, mid, result)
                            consecutive_errors = consecutive_errors + 1 if result == 'error' else 0
                            if result == 'permission' or consecutive_errors >= 5:
                                self.journal.set_enabled(chat, False)
                                self.journal.job_status(job_id, 'paused', 'permission' if result == 'permission' else 'consecutive_errors')
                                return
                    if result is None:
                        if not await self.wait_flood(job_id, flood_seconds): return
                        break
        except asyncio.CancelledError:
            job = self.journal.job(job_id)
            if job[3] == 'running':
                self.journal.set_enabled(job[1], False)
                self.journal.job_status(job_id, 'paused', 'interrupted')
            raise
        except Exception:
            log.exception('Job %s paused', job_id)
            job = self.journal.job(job_id)
            if job[3] == 'running':
                self.journal.set_enabled(job[1], False)
                self.journal.job_status(job_id, 'paused', 'network_or_access')

    async def shutdown(self):
        tasks = list(self.tasks.values())
        for task in tasks: task.cancel()
        if tasks: await asyncio.gather(*tasks, return_exceptions=True)
