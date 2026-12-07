import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from bot.journal import Journal
from bot.services.jobs import Jobs

class JobTests(unittest.IsolatedAsyncioTestCase):
    def make(self, journal, count=3):
        records = [dict(channel_chat_id='-1', status='active', anime_name='A', season_num='1', anime_type='TV', quality='720p', channel_messages_parse_ok=True, channel_message_ids=list(range(1,count+1)), episodes_parse_ok=True, episodes=list(range(1,count+1)))]
        client = SimpleNamespace(get_messages=AsyncMock(side_effect=lambda chat, ids: [SimpleNamespace(id=i) for i in ids]))
        service = SimpleNamespace(journal=journal, cfg=SimpleNamespace(interval=120,delay=0), client=client,
            api=SimpleNamespace(uploads=AsyncMock(return_value=records)), resolve_channel=AsyncMock(), edit=AsyncMock(return_value='edited'), lock=lambda chat: self.lock, note_flood=lambda seconds: None, cooldown_remaining=lambda: 0)
        return service, Jobs(service)
    async def asyncSetUp(self): self.lock = asyncio.Lock()
    async def wait(self, jobs, job):
        task = jobs.tasks.get(job)
        if task: await task
    async def test_bulk_10000_checkpoints(self):
        j = Journal(':memory:'); service, jobs = self.make(j, 10000)
        job = await jobs.create(-1,'scan'); await self.wait(jobs, job)
        summary = j.job_summary(job)
        self.assertEqual((summary['total'], summary['pending'], summary['failed']), (10000,0,0))
        self.assertEqual(j.job(job)[3], 'completed')
        self.assertEqual(service.client.get_messages.await_count, 10200)
    async def test_pause_resume_and_duplicate(self):
        j = Journal(':memory:'); service, jobs = self.make(j, 3)
        gate = asyncio.Event()
        async def slow(*a,**kw):
            await gate.wait(); return 'edited'
        service.edit.side_effect = slow
        job = await jobs.create(-1,'scan')
        await asyncio.sleep(0)
        with self.assertRaises(ValueError): await jobs.create(-1,'scan')
        jobs.pause(-1); gate.set(); await self.wait(jobs, job)
        self.assertEqual(j.job(job)[3], 'paused')
        self.assertFalse(j.enabled(-1))
        await jobs.resume(-1); await self.wait(jobs,job)
        self.assertEqual(j.job(job)[3], 'completed')
        self.assertEqual(j.job_summary(job)['pending'],0)
    async def test_restart_is_paused_without_auto_edit(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d,'x.db')
            j=Journal(path); service,jobs=self.make(j)
            j.set_enabled(-1,True)
            job=j.create_job(-1,'scan',[(1,None,'pending',None)])
            j.job_status(job,'running'); j.db.close()
            reopened=Journal(path); _, new=self.make(reopened)
            self.assertEqual(reopened.job(job)[3], 'paused')
            self.assertFalse(reopened.enabled(-1))
            self.assertEqual(reopened.job_summary(job)['pending'], 1)
    async def test_failure_stops_automatic_sync(self):
        j=Journal(':memory:'); service,jobs=self.make(j)
        service.edit.side_effect=['edited','conflict','permission']
        job=await jobs.create(-1,'scan'); await self.wait(jobs,job)
        self.assertEqual(j.job_summary(job)['failed'],2)
        self.assertFalse(j.enabled(-1))
        self.assertEqual(j.job_failures(job),[(2,'conflict'),(3,'permission')])
    async def test_api_failure_does_not_enable(self):
        j=Journal(':memory:'); service,jobs=self.make(j)
        service.api.uploads.side_effect = RuntimeError('down')
        with self.assertRaises(RuntimeError): await jobs.create(-1,'scan')
        self.assertFalse(j.enabled(-1)); self.assertIsNone(j.active_job(-1))
    async def test_retry_snapshot_updates_metadata(self):
        j=Journal(':memory:'); service,jobs=self.make(j, 1)
        service.edit.side_effect=['conflict','edited']
        job=await jobs.create(-1,'scan'); await self.wait(jobs,job)
        second=await jobs.retry(-1); await self.wait(jobs,second)
        self.assertEqual(j.job_summary(second)['failed'],0)
        self.assertTrue(j.enabled(-1))
    async def test_stop_during_preparation_does_not_launch(self):
        j=Journal(':memory:'); service,jobs=self.make(j)
        gate=asyncio.Event()
        async def delayed(chat):
            await gate.wait(); return []
        service.api.uploads.side_effect=delayed
        task=asyncio.create_task(jobs.create(-1,'scan'))
        await asyncio.sleep(0)
        jobs.pause(-1); gate.set()
        with self.assertRaises(ValueError): await task
        self.assertIsNone(j.active_job(-1)); self.assertFalse(j.enabled(-1))
    async def test_permission_failure_pauses_remaining(self):
        j=Journal(':memory:'); service,jobs=self.make(j,3)
        service.edit.side_effect=['permission','edited','edited']
        job=await jobs.create(-1,'scan'); await self.wait(jobs,job)
        self.assertEqual(j.job(job)[3],'paused')
        self.assertEqual(j.job(job)[4],'permission')
        self.assertEqual(j.job_summary(job)['pending'],2)
        self.assertFalse(j.enabled(-1))
    async def test_resume_revalidates_changed_uploader_metadata(self):
        j=Journal(':memory:'); service,jobs=self.make(j, 3)
        gate=asyncio.Event()
        async def slow(*args, **kwargs):
            await gate.wait(); return 'edited'
        service.edit.side_effect=slow
        job=await jobs.create(-1,'scan'); await asyncio.sleep(0)
        jobs.pause(-1); gate.set(); await self.wait(jobs,job)
        # A removed upload must not be changed using stale metadata.
        service.api.uploads.return_value=[]
        await jobs.resume(-1); await self.wait(jobs,job)
        self.assertEqual(service.edit.await_count, 1)
        self.assertEqual(j.job_summary(job)['pending'],0)
    async def test_bounded_history(self):
        j=Journal(':memory:'); _,jobs=self.make(j,0)
        for _ in range(7):
            job=await jobs.create(-1,'scan'); await self.wait(jobs,job)
        self.assertEqual(j.db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0],5)
    async def test_shutdown_pauses_and_disables(self):
        j=Journal(':memory:'); service,jobs=self.make(j,3)
        gate=asyncio.Event()
        async def slow(*a,**kw): await gate.wait(); return 'edited'
        service.edit.side_effect=slow
        job=await jobs.create(-1,'scan'); await asyncio.sleep(0)
        await jobs.shutdown()
        self.assertEqual(j.job(job)[3], 'paused')
        self.assertFalse(j.enabled(-1))
    async def test_automatic_pause_after_consecutive_errors(self):
        j=Journal(':memory:'); service,jobs=self.make(j,8)
        service.edit.return_value='error'
        job=await jobs.create(-1,'scan'); await self.wait(jobs,job)
        self.assertEqual(j.job(job)[4], 'consecutive_errors')
        self.assertEqual(j.job_summary(job)['pending'], 3)
    async def test_restore_job_preserves_manual_changes(self):
        import pickle
        j=Journal(':memory:'); service,jobs=self.make(j,2)
        j.prepare(-1,1,'original-one',pickle.dumps([]),'generated-one'); j.complete(-1,1)
        j.prepare(-1,2,'original-two',pickle.dumps([]),'generated-two'); j.complete(-1,2)
        async def fetch(chat,ids):
            return [SimpleNamespace(id=i,message='generated-one' if i==1 else 'manual-change',entities=[]) for i in ids]
        service.client.get_messages.side_effect=fetch
        service.write_message=AsyncMock()
        job=await jobs.create(-1,'restore'); await self.wait(jobs,job)
        self.assertIsNone(j.get(-1,1))
        self.assertIsNotNone(j.get(-1,2))
        self.assertEqual(j.job_summary(job)['counts'], {'conflict':1,'restored':1})
        service.write_message.assert_awaited_once()
        self.assertFalse(j.enabled(-1))
    async def test_flood_wait_retries_same_message(self):
        from telethon.errors import FloodWaitError
        j=Journal(':memory:'); service,jobs=self.make(j,1)
        service.edit.side_effect=[FloodWaitError(request=None,capture=1),'edited']
        jobs.wait_flood=AsyncMock(return_value=True)
        job=await jobs.create(-1,'scan'); await self.wait(jobs,job)
        self.assertEqual(j.job_summary(job)['pending'],0)
        self.assertEqual(service.edit.await_count,2)
        jobs.wait_flood.assert_awaited_once()
    async def test_flood_wait_can_be_paused(self):
        j=Journal(':memory:'); service,jobs=self.make(j,0)
        service.cooldown_remaining=lambda: 100
        job=j.create_job(-1,'scan',[]); j.job_status(job,'running')
        waiter=asyncio.create_task(jobs.wait_flood(job,100))
        await asyncio.sleep(0)
        jobs.pause(-1)
        self.assertFalse(await asyncio.wait_for(waiter, timeout=2))
    async def test_discovery_reads_range_records_files_without_editing(self):
        from telethon.tl.types import MessageMediaDocument
        j=Journal(':memory:'); service,jobs=self.make(j,0)
        async def fetch(chat,ids):
            return [SimpleNamespace(id=i, media=MessageMediaDocument()) if i in (1,3) else None for i in ids]
        service.client.get_messages.side_effect=fetch
        job=await jobs.create(-1,'discover',discovery_end=4)
        await self.wait(jobs,job)
        self.assertEqual(j.observed(-1), [1,3])
        self.assertEqual(j.discovery_progress(job), (5,4,2))
        self.assertEqual(j.job(job)[3], 'completed')
        service.edit.assert_not_awaited()
        self.assertFalse(j.enabled(-1))
    async def test_switch_preserves_old_job_and_resume(self):
        j=Journal(':memory:'); service,jobs=self.make(j, 3)
        gate=asyncio.Event()
        async def slow(*a,**kw): await gate.wait(); return 'edited'
        service.edit.side_effect=slow
        first=await jobs.create(-1,'scan'); await asyncio.sleep(0)
        switch=asyncio.create_task(jobs.suspend_for_switch(-1))
        await asyncio.sleep(0); gate.set(); await switch
        self.assertEqual(j.job(first)[3],'suspended')
        self.assertGreater(j.job_summary(first)['pending'],0)
        other=await jobs.create(-2,'scan'); await self.wait(jobs,other)
        await jobs.resume_suspended(-1,first); await self.wait(jobs,first)
        self.assertEqual(j.job(first)[3],'completed')
    async def test_global_exclusivity(self):
        j=Journal(':memory:'); service,jobs=self.make(j, 3)
        gate=asyncio.Event()
        async def slow(*a,**kw): await gate.wait(); return 'edited'
        service.edit.side_effect=slow
        job=await jobs.create(-1,'scan'); await asyncio.sleep(0)
        with self.assertRaises(ValueError): await jobs.create(-2,'restore')
        jobs.pause(-1); gate.set(); await self.wait(jobs,job)
    async def test_discovery_pause_during_read_commits_cursor(self):
        from telethon.tl.types import MessageMediaDocument
        j=Journal(':memory:'); service,jobs=self.make(j,0)
        gate=asyncio.Event()
        async def fetch(chat,ids):
            await gate.wait()
            return [SimpleNamespace(id=i, media=MessageMediaDocument()) if i==1 else None for i in ids]
        service.client.get_messages.side_effect=fetch
        job=await jobs.create(-1,'discover',discovery_end=100)
        await asyncio.sleep(0); jobs.pause(-1); gate.set()
        await self.wait(jobs,job)
        self.assertEqual(j.job(job)[3],'paused')
        self.assertEqual(j.discovery_progress(job), (51,100,1))
        self.assertEqual(j.observed(-1),[1])
    async def test_discovery_interruption_and_resume_cursor(self):
        from telethon.tl.types import MessageMediaDocument
        j=Journal(':memory:'); service,jobs=self.make(j,0)
        gate=asyncio.Event()
        async def fetch(chat,ids):
            await gate.wait()
            return [SimpleNamespace(id=i,media=MessageMediaDocument()) if i in (1,55) else None for i in ids]
        service.client.get_messages.side_effect=fetch
        job=await jobs.create(-1,'discover',discovery_end=60)
        await asyncio.sleep(0); jobs.pause(-1); gate.set(); await self.wait(jobs,job)
        self.assertEqual(j.discovery_progress(job)[0],51)
        await jobs.resume(-1); await self.wait(jobs,job)
        self.assertEqual(j.discovery_progress(job),(61,60,2))
        self.assertEqual(j.observed(-1),[1,55])
        self.assertFalse(j.enabled(-1))
    async def test_discovery_misaligned_response_does_not_advance_cursor(self):
        from telethon.tl.types import MessageMediaDocument
        j=Journal(':memory:'); service,jobs=self.make(j,0)
        service.client.get_messages.side_effect=lambda chat,ids: [SimpleNamespace(id=99,media=MessageMediaDocument())]+[None]*(len(ids)-1)
        job=await jobs.create(-1,'discover',discovery_end=3); await self.wait(jobs,job)
        self.assertEqual(j.job(job)[3], 'paused')
        self.assertEqual(j.discovery_progress(job), (1,3,0))
        self.assertEqual(j.observed(-1), [])
    async def test_rollback_accepts_generated_code_entity(self):
        import pickle
        from bot.formatting import generated_entities
        from bot.metadata import caption
        j=Journal(':memory:'); service,jobs=self.make(j,0)
        generated=caption(1,{'name':'A','source':'WEB-DL'})
        j.prepare(-1,1,'original',pickle.dumps([]),generated); j.complete(-1,1)
        async def fetch(chat,ids):
            return [SimpleNamespace(id=i,message=generated,entities=generated_entities(generated,i)) for i in ids]
        service.client.get_messages.side_effect=fetch; service.write_message=AsyncMock()
        job=await jobs.create(-1,'restore'); await self.wait(jobs,job)
        self.assertIsNone(j.get(-1,1))
        self.assertEqual(j.job_summary(job)['counts'],{'restored':1})
