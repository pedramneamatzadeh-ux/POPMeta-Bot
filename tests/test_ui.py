import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from telegram import ReplyKeyboardMarkup
from bot.handlers.management import build_handlers
from bot.keyboards import main_menu, ib, DATABASES, STATS
from bot.journal import Journal

class UITests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = SimpleNamespace(owner=123)
        self.journal = Journal(':memory:'); self.journal.init_jobs()
        self.api = SimpleNamespace(channels=AsyncMock(return_value=[{'chat_id':'-10012','name':'آرشیو'}]))
        self.svc = SimpleNamespace(api=self.api, journal=self.journal, cfg=SimpleNamespace(interval=120))
        self.jobs = SimpleNamespace(create=AsyncMock(return_value=42), pause=lambda chat: None, preparing=set(), generation={})
        self.menu, self.text_menu, self.callback = build_handlers(self.cfg, self.svc, self.jobs)
        self.message = SimpleNamespace(text='', reply_text=AsyncMock(return_value=SimpleNamespace(message_id=7)))
        self.user = SimpleNamespace(id=123)
        self.update = SimpleNamespace(effective_user=self.user, effective_chat=SimpleNamespace(type='private'), effective_message=self.message)
        self.context = SimpleNamespace(user_data={}, bot=SimpleNamespace(edit_message_reply_markup=AsyncMock()))

    async def test_start_displays_uploader_style_reply_keyboard(self):
        await self.menu(self.update, self.context)
        self.assertIsInstance(self.message.reply_text.await_args.kwargs['reply_markup'], ReplyKeyboardMarkup)
        self.assertEqual(main_menu().keyboard[0][0].text, DATABASES)
        self.assertEqual(ib('❌ انصراف', callback_data='x').style, 'danger')

    async def test_database_list_and_close_previous_panel(self):
        self.message.text = DATABASES
        await self.text_menu(self.update, self.context)
        self.assertEqual(self.context.user_data['channels'], {-10012:'آرشیو'})
        self.assertEqual(self.context.user_data['panel_message_id'], 7)
        self.message.text = STATS
        await self.text_menu(self.update, self.context)
        self.context.bot.edit_message_reply_markup.assert_awaited_once()
        self.assertIn('آمار', self.message.reply_text.await_args.args[0])

    async def test_private_owner_required(self):
        self.update.effective_user = SimpleNamespace(id=456)
        await self.menu(self.update, self.context)
        self.message.reply_text.assert_not_awaited()
        self.message.text = DATABASES
        await self.text_menu(self.update, self.context)
        self.api.channels.assert_not_awaited()

    async def test_closed_panel_callback_rejected(self):
        query = SimpleNamespace(message=SimpleNamespace(message_id=55), answer=AsyncMock(), data='askrestore:-10012')
        self.update.callback_query = query
        self.context.user_data['panel_message_id'] = 56
        await self.callback(self.update, self.context)
        self.assertTrue(query.answer.await_args.kwargs['show_alert'])

    async def test_access_selected_database(self):
        self.context.user_data.update(panel_message_id=7, channels={-10012: 'آرشیو'})
        query = SimpleNamespace(message=SimpleNamespace(message_id=7), answer=AsyncMock(), edit_message_text=AsyncMock(), data='db:-10012')
        self.update.callback_query = query
        await self.callback(self.update, self.context)
        self.assertIn('آرشیو', query.edit_message_text.await_args.args[0])

    async def test_confirmation_and_cancel_do_not_mutate(self):
        self.context.user_data.update(panel_message_id=7, channels={-10012: 'آرشیو'})
        self.jobs.create = AsyncMock()
        query = SimpleNamespace(message=SimpleNamespace(message_id=7), answer=AsyncMock(), edit_message_text=AsyncMock(), data='askrestore:-10012')
        self.update.callback_query = query
        await self.callback(self.update, self.context)
        self.assertIn('تأیید', query.edit_message_text.await_args.args[0])
        self.jobs.create.assert_not_awaited()
        query.data = 'db:-10012'
        await self.callback(self.update, self.context)
        self.jobs.create.assert_not_awaited()

    async def test_restoration_result_keeps_back_button_usable(self):
        self.context.user_data.update(panel_message_id=7, channels={-10012: 'آرشیو'})
        self.jobs.create = AsyncMock(return_value=42)
        reply = AsyncMock(return_value=SimpleNamespace(message_id=8))
        query = SimpleNamespace(message=SimpleNamespace(message_id=7, reply_text=reply), answer=AsyncMock(), edit_message_text=AsyncMock(), data='restore:-10012')
        self.update.callback_query = query
        await self.callback(self.update, self.context)
        self.assertEqual(self.context.user_data['panel_message_id'], 8)
        self.jobs.create.assert_awaited_once_with(-10012, 'restore')

    async def test_progress_and_pause_controls(self):
        self.context.user_data.update(panel_message_id=7, channels={-10012:'آرشیو'})
        job = self.journal.create_job(-10012, 'scan', [(1,None,'done','edited'),(2,None,'pending',None)])
        self.journal.job_status(job,'running')
        query = SimpleNamespace(message=SimpleNamespace(message_id=7), answer=AsyncMock(), edit_message_text=AsyncMock(), data='progress:-10012')
        self.update.callback_query=query
        await self.callback(self.update, self.context)
        self.assertIn('1 / 2', query.edit_message_text.await_args.args[0])
        labels=[b.text for row in query.edit_message_text.await_args.kwargs['reply_markup'].inline_keyboard for b in row]
        self.assertIn('⏸ توقف موقت', labels)

    async def test_stop_and_restore_are_blue(self):
        self.context.user_data.update(panel_message_id=7, channels={-10012:'آرشیو'})
        query = SimpleNamespace(message=SimpleNamespace(message_id=7), answer=AsyncMock(), edit_message_text=AsyncMock(), data='db:-10012')
        self.update.callback_query=query
        await self.callback(self.update,self.context)
        buttons=[b for row in query.edit_message_text.await_args.kwargs['reply_markup'].inline_keyboard for b in row]
        self.assertEqual(next(b for b in buttons if b.text=='⏸ توقف').style,'primary')
        self.assertEqual(next(b for b in buttons if b.text=='↩️ بازگردانی').style,'primary')
        self.assertTrue(any('بررسی مجدد' in b.text for b in buttons))
    async def test_unknown_list_excludes_active_and_inactive(self):
        self.context.user_data.update(panel_message_id=7, channels={-10012:'آرشیو'})
        for mid in (1,2,3): self.journal.observe(-10012,mid)
        self.api.uploads=AsyncMock(return_value=[{'channel_messages_parse_ok':True, 'channel_message_ids':[1,2], 'status':'inactive'}])
        query=SimpleNamespace(message=SimpleNamespace(message_id=7), answer=AsyncMock(), edit_message_text=AsyncMock(), data='unknown:-10012')
        self.update.callback_query=query
        await self.callback(self.update,self.context)
        self.assertIn('https://t.me/c/12/3', query.edit_message_text.await_args.args[0])
        self.api.uploads.assert_awaited_once_with(-10012,status=None)
    async def test_discovery_end_accepts_matching_private_link(self):
        self.context.user_data.update(discovery_input=-10012, channels={-10012:'آرشیو'})
        self.message.text='https://t.me/c/12/500'
        await self.text_menu(self.update,self.context)
        self.assertEqual(self.context.user_data['discovery_limit'],(-10012,500))
        self.assertIn('۱ تا 500',self.message.reply_text.await_args.args[0])
    async def test_heavy_operation_prompts_to_switch(self):
        self.context.user_data.update(panel_message_id=7,channels={-10012:'آرشیو'})
        job=self.journal.create_job(-10012,'scan',[(1,None,'pending',None)])
        self.journal.job_status(job,'running')
        query=SimpleNamespace(message=SimpleNamespace(message_id=7), answer=AsyncMock(), edit_message_text=AsyncMock(), data='restore:-10012')
        self.update.callback_query=query
        await self.callback(self.update,self.context)
        self.assertIn('پیشرفت', query.edit_message_text.await_args.args[0])
        self.jobs.create.assert_not_awaited()

    async def test_discovery_rejects_other_channel_link(self):
        self.context.user_data.update(discovery_input=-10012, channels={-10012:'آرشیو'})
        self.message.text='https://t.me/c/99/500'
        await self.text_menu(self.update,self.context)
        self.assertNotIn('discovery_limit',self.context.user_data)
        self.assertIn('همان کانال',self.message.reply_text.await_args.args[0])

    async def test_keep_existing_does_not_start_new_job(self):
        self.context.user_data.update(panel_message_id=7,channels={-10012:'آرشیو'})
        job=self.journal.create_job(-10012,'scan',[(1,None,'pending',None)])
        self.journal.job_status(job,'running')
        query=SimpleNamespace(message=SimpleNamespace(message_id=7),answer=AsyncMock(),edit_message_text=AsyncMock(),data='restore:-10012')
        self.update.callback_query=query
        await self.callback(self.update,self.context)
        query.data='keep:-10012'
        await self.callback(self.update,self.context)
        self.assertEqual(self.journal.job(job)[3],'running')
        self.jobs.create.assert_not_awaited()

    async def test_confirm_switch_suspends_existing_before_new_job(self):
        from unittest.mock import patch
        self.context.user_data.update(panel_message_id=7,channels={-10012:'آرشیو'})
        old=self.journal.create_job(-10012,'scan',[(1,None,'pending',None)])
        self.journal.job_status(old,'running')
        async def suspend(chat):
            self.journal.job_status(old,'suspended','owner')
        self.jobs.suspend_for_switch=AsyncMock(side_effect=suspend)
        reply=AsyncMock(return_value=SimpleNamespace(message_id=8))
        query=SimpleNamespace(message=SimpleNamespace(message_id=7,reply_text=reply),answer=AsyncMock(),edit_message_text=AsyncMock(),data='restore:-10012')
        self.update.callback_query=query
        await self.callback(self.update,self.context)
        query.data='switch:-10012'
        with patch('bot.handlers.management.check_channel',new=AsyncMock(return_value=None)):
            await self.callback(self.update,self.context)
        self.assertEqual(self.journal.job(old)[3],'suspended')
        self.jobs.create.assert_awaited_once_with(-10012,'restore')
        self.jobs.suspend_for_switch.assert_awaited_once_with(-10012)

    async def test_enable_monitor_checks_access_and_persists(self):
        import asyncio
        from unittest.mock import patch
        self.context.user_data.update(panel_message_id=7, channels={-10012:'آرشیو'})
        self.svc.resolve_channel=AsyncMock()
        lock=asyncio.Lock()
        self.svc.lock=lambda chat: lock
        query=SimpleNamespace(message=SimpleNamespace(message_id=7),answer=AsyncMock(),edit_message_text=AsyncMock(),data='monon:-10012')
        self.update.callback_query=query
        with patch('bot.handlers.management.check_channel',new=AsyncMock(return_value=None)):
            await self.callback(self.update,self.context)
        self.assertTrue(self.journal.enabled(-10012))
        self.assertIn('پایش روشن شد',query.edit_message_text.await_args.args[0])
        self.assertEqual(self.journal.monitor_due(1000,120),(-10012,))

    async def test_enable_monitor_rejects_unresolved_restoration(self):
        self.context.user_data.update(panel_message_id=7, channels={-10012:'آرشیو'})
        job=self.journal.create_job(-10012,'restore',[])
        self.journal.job_status(job,'paused')
        query=SimpleNamespace(message=SimpleNamespace(message_id=7),answer=AsyncMock(),edit_message_text=AsyncMock(),data='monon:-10012')
        self.update.callback_query=query
        await self.callback(self.update,self.context)
        self.assertFalse(self.journal.enabled(-10012))
        self.assertIn('متوقف‌شده',query.edit_message_text.await_args.args[0])
