import unittest
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock
from telethon.tl.types import MessageMediaDocument, MessageEntityBold
from bot.journal import Journal
from main import Service, ChannelNotResolved, SafeFormatter

class ServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.msg = SimpleNamespace(id=12, media=MessageMediaDocument(), message='original', entities=[MessageEntityBold(0, 4)])
        self.client = SimpleNamespace(get_messages=AsyncMock(), get_input_entity=AsyncMock(), edit_message=AsyncMock())
        self.api = SimpleNamespace(uploads=AsyncMock())
        self.journal = Journal(':memory:')
        self.svc = Service(SimpleNamespace(delay=0), self.client, self.api, self.journal)
    async def test_edit_and_restore_preserves_entities(self):
        self.assertEqual(await self.svc.edit(1, self.msg, {}), 'edited')
        self.assertEqual(self.journal.get(1,12)[0], 'original')
        generated = self.journal.get(1,12)[2]
        self.client.get_messages.return_value = SimpleNamespace(message=generated, entities=[])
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
        self.assertIn('🆔 آیدی عددی پیام: 12', self.client.edit_message.await_args.args[2])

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
