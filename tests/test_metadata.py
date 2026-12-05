import unittest
from bot.metadata import index_records, caption
from bot.journal import Journal

class Tests(unittest.TestCase):
    def row(self, **kw):
        r = dict(channel_chat_id='-1001', status='active', anime_name='Dororo', season_num='1', anime_type='TV', quality='720p', channel_messages_parse_ok=True, channel_message_ids=[10,11], episodes_parse_ok=True, episodes=[1,2])
        r.update(kw); return r
    def test_metadata(self):
        m, conflicts = index_records([self.row(), self.row(channel_chat_id='-1002', anime_name='Wrong')],-1001)
        self.assertEqual(m[11]['episode'], '2')
        self.assertIn('Dororo', caption(10,m[10])); self.assertFalse(conflicts)
    def test_ambiguous_and_conflicts(self):
        m, _ = index_records([self.row(episodes=[1])],-1001)
        self.assertEqual(m[10]['episode'], '')
        m, conflicts = index_records([self.row(), self.row(quality='480p')],-1001)
        self.assertEqual(conflicts, {10,11}); self.assertFalse(m)
    def test_invalid_list(self):
        m, _ = index_records([self.row(channel_messages_parse_ok=False),self.row(channel_message_ids=[True])],-1001)
        self.assertFalse(m)
    def test_caption_format_and_movies(self):
        from bot.metadata import caption
        self.assertEqual(caption(11, {'name': 'Look Back', 'season': '2', 'episode': '1', 'quality': '480p', 'type': 'سینمایی'}),
            '⛩ Anime Name: Look Back\n🏵 Season: -\n✨ Season Episode Count: -\n🕯 File Episode: 1\n🎥 Quality: 480p\n🏷 Type: Movie\n🆔 Message ID: 11')
        self.assertEqual(caption(12), '⛩ Anime Name: -\n🏵 Season: -\n✨ Season Episode Count: -\n🕯 File Episode: -\n🎥 Quality: -\n🏷 Type: -\n🆔 Message ID: 12')
    def test_journal_write_ahead(self):
        j = Journal(':memory:'); j.prepare(1,2,'before',b'e','first'); j.complete(1,2)
        j.prepare(1,2,'first',b'x','second')
        self.assertEqual(j.get(1,2), ('before',b'e','first','second'))
        j.observe(1,2); j.observe(1,2); self.assertEqual(j.observed(1), [2])
        j.delete(1,2); self.assertIsNone(j.get(1,2))

if __name__ == '__main__': unittest.main()
