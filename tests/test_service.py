import unittest
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock
from telethon.tl.types import MessageMediaDocument, MessageEntityBold
from bot.journal import Journal
from main import Service, ChannelNotResolved, SafeFormatter
from bot.formatting import generated_entities

class ServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.msg = SimpleNamespace(id=12, media=MessageMediaDocument(), message='original', entities=[MessageEntityBold(0, 4)])
        self.client = SimpleNamespace(get_messages=AsyncMock(), get_input_entity=AsyncMock(), edit_message=AsyncMock())
        self.client.get_messages.return_value = self.msg
        self.api = SimpleNamespace(uploads=AsyncMock())
        self.journal = Journal(':memory:')
        self.svc = Service(SimpleNamespace(delay=0), self.client, self.api, self.journal)
    async def test_edit_and_restore_preserves_entities(self):
        self.assertEqual(await self.svc.edit(1, self.msg, {}), 'edited')
        self.assertEqual(self.journal.get(1,12)[0], 'original')
        generated = self.journal.get(1,12)[2]
        self.client.get_messages.return_value = SimpleNamespace(message=generated, entities=generated_entities(generated,12))
        result = await self.svc.restore(1)
        self.assertEqual(result['restored'], 1)
        self.assertEqual(self.client.edit_message.await_args.kwargs['formatting_entities'], [MessageEntityBold(0,4)])
        self.assertIsNone(self.journal.get(1,12))
    async def test_manual_change_not_overwritten(self):
        await self.svc.edit(1, self.msg, {})
        self.client.get_messages.return_value = SimpleNamespace(message='manual change', entities=[])
        result = await self.svc.restore(1)
        self.assertEqual(result['conflict'], 1)
        self.assertIsNotNone(self.journal.get(1,12))
    async def test_api_failure_never_enables_or_edits(self):
        self.api.uploads.side_effect = RuntimeError('api unavailable')
        with self.assertRaises(RuntimeError): await self.svc.scan(1, enable=True)
        self.assertFalse(self.journal.enabled(1))
        self.client.edit_message.assert_not_awaited()
    async def test_known_new_message_and_api_metadata(self):
        self.journal.observe(1,12)
        self.api.uploads.return_value = []
        self.client.get_messages.return_value = [self.msg]
        result = await self.svc.scan(1, enable=True)
        self.assertEqual(result['edited'], 1)
        self.assertTrue(self.journal.enabled(1))
        self.assertIn('🆔 Message ID: 12', self.client.edit_message.await_args.args[2])

    async def test_unknown_channel_does_not_enable_or_edit(self):
        self.api.uploads.return_value = []
        self.client.get_input_entity.side_effect = ValueError('unknown entity')
        with self.assertRaises(ChannelNotResolved): await self.svc.scan(1, enable=True)
        self.assertFalse(self.journal.enabled(1))
        self.client.edit_message.assert_not_awaited()
    def test_redacts_token_in_traceback(self):
        fake = '123456789:abcdef_ABC-123'
        try:
            raise ValueError('https://api.telegram.org/bot' + fake + '/getMe')
        except ValueError:
            import sys
            record = logging.LogRecord('test', logging.ERROR, '', 1, 'request failed', (), sys.exc_info())
            rendered = SafeFormatter().format(record)
        self.assertNotIn(fake, rendered)
        self.assertIn('[REDACTED]', rendered)

    async def test_new_file_placeholder_without_api(self):
        self.journal.set_enabled(1, True)
        await self.svc.observe(SimpleNamespace(chat_id=1, message=self.msg))
        self.api.uploads.assert_not_awaited()
        self.assertEqual(self.journal.observed(1), [12])
        text = self.client.edit_message.await_args.args[2]
        self.assertIn('⛩ Anime Name: -', text)
        self.assertIn('🆔 Message ID: 12', text)
    async def test_disabled_channel_does_not_change_new_files(self):
        await self.svc.observe(SimpleNamespace(chat_id=1, message=self.msg))
        self.client.edit_message.assert_not_awaited()

    async def test_failed_placeholder_is_retried(self):
        self.journal.set_enabled(1, True)
        self.client.edit_message.side_effect = [RuntimeError('failure'), None]
        await self.svc.observe(SimpleNamespace(chat_id=1, message=self.msg))
        self.api.uploads.return_value = []
        self.client.get_messages.return_value = [self.msg]
        result = await self.svc.scan(1)
        self.assertEqual(result['edited'], 1)
        self.assertEqual(self.client.edit_message.await_count, 2)

    async def test_previous_plain_caption_can_upgrade_and_restore(self):
        import pickle
        old=('⛩ Anime Name: -\n🏵 Season: -\n✨ Season Episode Count: -\n'
             '🕯 File Episode: -\n🎥 Quality: -\n🏷 Type: -\n🆔 Message ID: 12')
        original='before any bot edits'
        self.journal.prepare(1,12,original,pickle.dumps([]),old); self.journal.complete(1,12)
        oldmsg=SimpleNamespace(id=12,media=MessageMediaDocument(),message=old,entities=[])
        self.assertEqual(await self.svc.edit(1,oldmsg,{}),'edited')
        new=self.journal.get(1,12)[2]
        code=generated_entities(new,12)
        self.assertEqual(self.client.edit_message.await_args.kwargs['formatting_entities'],code)
        self.client.get_messages.return_value=SimpleNamespace(message=new,entities=code)
        self.assertEqual((await self.svc.restore(1))['restored'],1)
        self.assertEqual(self.client.edit_message.await_args.args[2],original)

    async def test_external_formatting_change_is_not_overwritten(self):
        await self.svc.edit(1,self.msg,{})
        new=self.journal.get(1,12)[2]
        self.client.get_messages.return_value=SimpleNamespace(message=new,entities=[])
        self.assertEqual((await self.svc.restore(1))['conflict'],1)

    async def test_uncertain_pending_edit_is_reconciled_before_next_change(self):
        import pickle
        from bot.metadata import caption
        first=caption(12,{'name':'A'})
        self.journal.prepare(1,12,'before',pickle.dumps([]),first)
        current=SimpleNamespace(id=12,media=MessageMediaDocument(),message=first,entities=generated_entities(first,12))
        self.client.edit_message.side_effect=RuntimeError('unavailable')
        self.assertEqual(await self.svc.edit(1,current,{'name':'B'}),'error')
        original, entities, last, pending=self.journal.get(1,12)
        self.assertEqual(last,first)
        self.assertIn('Anime Name: B',pending)
        self.assertEqual(original,'before')

    async def test_bot_api_new_file_is_queued_and_captions_once(self):
        self.journal.set_enabled(1,True)
        await self.svc.observe_id(1,12)
        await self.svc.observe_id(1,12)
        self.assertEqual(self.journal.observed(1),[12])
        self.assertEqual(self.client.edit_message.await_count,1)

    async def test_bot_api_new_file_is_queued_even_if_fetch_fails(self):
        self.journal.set_enabled(1,True)
        self.client.get_messages.side_effect=ValueError('entity not found')
        await self.svc.observe_id(1,12)
        self.assertEqual(self.journal.observed(1),[12])
        self.client.edit_message.assert_not_awaited()

    async def test_monitor_round_robin_does_not_starve_other_channels(self):
        self.journal.init_jobs()
        self.svc.cfg.interval=120
        self.journal.set_enabled(1,True); self.journal.set_enabled(2,True)
        jobs=SimpleNamespace(preparing=set(),create=AsyncMock())
        await self.svc.monitor_once(jobs)
        await self.svc.monitor_once(jobs)
        self.assertEqual([call.args[0] for call in jobs.create.await_args_list],[1,2])
