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
            '⛩ Anime Name: Look Back\n🏵 Season: -\n✨ Season Episode Count: -\n🕯 File Episode: 1\n🎥 Quality: 480p\n💿 Source: -\n🏷 Type: Movie\n🆔 Message ID: 11')
        self.assertEqual(caption(12), '⛩ Anime Name: -\n🏵 Season: -\n✨ Season Episode Count: -\n🕯 File Episode: -\n🎥 Quality: -\n💿 Source: -\n🏷 Type: -\n🆔 Message ID: 12')
    def test_journal_write_ahead(self):
        j = Journal(':memory:'); j.prepare(1,2,'before',b'e','first'); j.complete(1,2)
        j.prepare(1,2,'first',b'x','second')
        self.assertEqual(j.get(1,2), ('before',b'e','first','second'))
        j.observe(1,2); j.observe(1,2); self.assertEqual(j.observed(1), [2])
        j.delete(1,2); self.assertIsNone(j.get(1,2))

if __name__ == '__main__': unittest.main()

class SeasonCountTests(Tests):
    def test_counts_ranges_separately_by_quality_and_deduplicates(self):
        rows = [
            self.row(quality='480p', channel_message_ids=[10,11], episodes=[1,2], part_num='1'),
            self.row(quality='480p', channel_message_ids=[12,13], episodes=[3,4], part_num='2'),
            self.row(quality='480p', channel_message_ids=[14,15], episodes=[2,3]),
            self.row(quality='720p', channel_message_ids=[20,21,22], episodes=[1,2,3]),
            self.row(quality='480p', channel_message_ids=[30], episodes=[99], season_num='2'),
            self.row(quality='480p', channel_message_ids=[40], episodes=[100], channel_chat_id='-1002'),
            self.row(quality='480p', channel_message_ids=[50], episodes=[101], status='inactive'),
        ]
        mapping, conflicts = index_records(rows,-1001)
        self.assertFalse(conflicts)
        for mid in (10,11,12,13,14,15):
            self.assertEqual(mapping[mid]['season_total'], '4')
            self.assertIn('✨ Season Episode Count: 4', caption(mid,mapping[mid]))
        self.assertEqual(mapping[20]['season_total'], '3')
        self.assertEqual(mapping[30]['season_total'], '1')

    def test_unparseable_range_makes_count_unknown_only_for_its_group(self):
        rows=[self.row(), self.row(channel_message_ids=[12], episodes=None, episodes_parse_ok=False),
              self.row(channel_message_ids=[20], episodes=[1], quality='480p')]
        mapping, _ = index_records(rows,-1001)
        self.assertEqual(mapping[10]['season_total'], '')
        self.assertEqual(mapping[20]['season_total'], '1')
        self.assertIn('✨ Season Episode Count: -', caption(10,mapping[10]))

    def test_count_is_number_of_distinct_episodes_not_largest_episode(self):
        mapping, _ = index_records([self.row(episodes=[3,10])],-1001)
        self.assertEqual(mapping[10]['season_total'], '2')

    def test_movie_never_shows_count_even_if_present(self):
        mapping, _ = index_records([self.row(anime_type='سینمایی')],-1001)
        self.assertIn('✨ Season Episode Count: -', caption(10,mapping[10]))

    def test_early_missing_episode_data_and_record_missing_identifiers(self):
        rows=[self.row(episodes=[]), self.row(quality='',channel_message_ids=[12],episodes=[3])]
        mapping, _ = index_records(rows,-1001)
        self.assertEqual(mapping[10]['season_total'], '')
        self.assertEqual(mapping[12]['season_total'], '')

class SourceAndPartTests(unittest.TestCase):
    def row(self, **kwargs):
        data = dict(channel_chat_id='-1001', status='active', anime_name='Kusuriya no Hitorigoto', season_num='2', part_num='1', anime_type='سریالی', quality='1080p', channel_messages_parse_ok=True, channel_message_ids=[1740], episodes_parse_ok=True, episodes=[20], is_bluray=True)
        data.update(kwargs); return data
    def test_part_and_sources(self):
        m, _ = index_records([self.row()],-1001)
        text=caption(1740,m[1740])
        self.assertIn('🏵 Season: 2 Part 1',text)
        self.assertIn('💿 Source: Blu-ray',text)
        self.assertIn('🏷 Type: Series',text)
        m, _ = index_records([self.row(part_num=None,is_bluray=False)],-1001)
        self.assertIn('🏵 Season: 2\n',caption(1740,m[1740]))
        self.assertIn('💿 Source: WEB-DL',caption(1740,m[1740]))
        m, _ = index_records([self.row(is_bluray=None)],-1001)
        self.assertIn('💿 Source: -',caption(1740,m[1740]))
    def test_conflicting_source_or_part_is_not_silently_chosen(self):
        m, conflicts = index_records([self.row(), self.row(is_bluray=False)], -1001)
        self.assertEqual(conflicts,{1740})
        self.assertNotIn(1740,m)
