import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from telethon.tl.types import MessageMediaDocument
from bot.application import build_application
from bot.journal import Journal
from bot.services.captions import Service
from bot.services.jobs import Jobs

class MonitorIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_registered_file_is_updated_then_restored(self):
        message=SimpleNamespace(id=10, media=MessageMediaDocument(), message='original caption', entities=[])
        async def fetch(chat, ids):
            return [message for _ in ids] if isinstance(ids,list) else message
        async def write(chat, mid, text, formatting_entities):
            message.message=text; message.entities=formatting_entities
        client=SimpleNamespace(get_input_entity=AsyncMock(),get_messages=AsyncMock(side_effect=fetch),edit_message=AsyncMock(side_effect=write))
        row=dict(channel_chat_id='-1',status='active',anime_name='A',season_num='2',part_num='1',anime_type='سریالی',quality='1080p',channel_messages_parse_ok=True,channel_message_ids=[10],episodes_parse_ok=True,episodes=[20],is_bluray=False)
        api=SimpleNamespace(uploads=AsyncMock(return_value=[row]))
        journal=Journal(':memory:')
        svc=Service(SimpleNamespace(delay=0,interval=120),client,api,journal)
        jobs=Jobs(svc)
        first=await jobs.create(-1,'scan'); await jobs.tasks[first]
        self.assertIn('🏵 Season: 2 Part 1',message.message)
        self.assertIn('💿 Source: WEB-DL',message.message)
        self.assertEqual(len(message.entities),1)
        row['is_bluray']=True
        second=await jobs.create(-1,'scan'); await jobs.tasks[second]
        self.assertIn('💿 Source: Blu-ray',message.message)
        self.assertEqual(journal.get(-1,10)[0],'original caption')
        restore=await jobs.create(-1,'restore'); await jobs.tasks[restore]
        self.assertEqual(message.message,'original caption')
        self.assertEqual(message.entities,[])
        self.assertIsNone(journal.get(-1,10))

    async def test_channel_post_handler_passes_only_media(self):
        cfg=SimpleNamespace(token='123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi',owner=123)
        service=SimpleNamespace(observe_id=AsyncMock())
        app=build_application(cfg,service,SimpleNamespace())
        handler=app.handlers[0][-1]
        update=SimpleNamespace(channel_post=SimpleNamespace(chat_id=-100,message_id=9,document=object(),video=None,audio=None,animation=None,voice=None,video_note=None))
        await handler.callback(update,None)
        service.observe_id.assert_awaited_once_with(-100,9)
        update.channel_post.document=None
        await handler.callback(update,None)
        self.assertEqual(service.observe_id.await_count,1)
