import unittest
from bot.formatting import generated_entities, matches_generated, is_known_placeholder
from bot.metadata import caption

class FormattingTests(unittest.TestCase):
    def test_entity_uses_utf16_offset(self):
        text=caption(1740,{'name':'日本語 🐈','season':'2','part':'1','quality':'1080p','source':'Blu-ray'})
        entities=generated_entities(text,1740)
        self.assertEqual(len(entities),1)
        data=text.encode('utf-16-le'); e=entities[0]
        self.assertEqual(data[e.offset*2:(e.offset+e.length)*2].decode('utf-16-le'),'1740')
        self.assertTrue(matches_generated(text,entities,text,1740))
        self.assertFalse(matches_generated(text,[],text,1740))
    def test_old_and_new_placeholders(self):
        legacy=('⛩ Anime Name: -\n🏵 Season: -\n✨ Season Episode Count: -\n'
                '🕯 File Episode: -\n🎥 Quality: -\n🏷 Type: -\n🆔 Message ID: 12')
        self.assertTrue(is_known_placeholder(12, legacy, None))
        self.assertTrue(is_known_placeholder(12, caption(12), None))
        self.assertFalse(is_known_placeholder(12, legacy.replace('Anime Name: -','Anime Name: Some name'),None))
