import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from telegram.error import BadRequest, NetworkError
from bot.panel import check_channel, result_text

class PanelTests(unittest.IsolatedAsyncioTestCase):
    async def test_membership(self):
        bot = SimpleNamespace(id=1, get_chat_member=AsyncMock())
        bot.get_chat_member.side_effect = BadRequest('not found')
        self.assertIn('عضو کانال نیست', await check_channel(bot, -1))
        bot.get_chat_member.side_effect = NetworkError('timeout')
        self.assertIn('شبکه', await check_channel(bot, -1))
        bot.get_chat_member.side_effect = None
        bot.get_chat_member.return_value = SimpleNamespace(status='member')
        self.assertIn('مدیر کانال نیست', await check_channel(bot, -1))
        bot.get_chat_member.return_value = SimpleNamespace(status='administrator', can_edit_messages=False)
        self.assertIn('دسترسی ویرایش', await check_channel(bot, -1))
        bot.get_chat_member.return_value = SimpleNamespace(status='administrator', can_edit_messages=True)
        self.assertIsNone(await check_channel(bot, -1))
    def test_counts(self):
        self.assertIn('محدودیت سرعت', result_text({'rate_limited': 1}))
