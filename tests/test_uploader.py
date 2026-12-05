import unittest
import httpx
from bot.uploader import UploaderAPI

class APITests(unittest.IsolatedAsyncioTestCase):
    async def test_pages_and_auth(self):
        seen = []
        def handler(request):
            seen.append(request)
            if request.url.params.get('cursor') == 'next':
                return httpx.Response(200, json={'items':[{'id':'b'}], 'pagination':{'has_more':False}})
            return httpx.Response(200, json={'items':[{'id':'a'}], 'pagination':{'has_more':True, 'next_cursor':'next'}})
        api = UploaderAPI('http://localhost:8099', 'secret', httpx.MockTransport(handler))
        try:
            self.assertEqual([x['id'] for x in await api.uploads(-1001)], ['a','b'])
            self.assertEqual(seen[0].headers['authorization'], 'Bearer secret')
            self.assertEqual(seen[0].url.params['channel_chat_id'], '-1001')
        finally: await api.close()
    async def test_repeated_cursor_fails(self):
        def handler(request): return httpx.Response(200, json={'items':[], 'pagination':{'has_more':True, 'next_cursor':'same'}})
        api = UploaderAPI('http://localhost', 'x', httpx.MockTransport(handler))
        try:
            with self.assertRaises(ValueError): await api.uploads(1)
        finally: await api.close()
    async def test_no_partial_result_on_error(self):
        def handler(request):
            if request.url.params.get('cursor'): return httpx.Response(401)
            return httpx.Response(200, json={'items':[{'id':'a'}], 'pagination':{'has_more':True, 'next_cursor':'next'}})
        api = UploaderAPI('http://localhost', 'x', httpx.MockTransport(handler))
        try:
            with self.assertRaises(httpx.HTTPStatusError): await api.uploads(1)
        finally: await api.close()
    async def test_uploads_all_statuses_omits_status_filter(self):
        seen=[]
        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={'items':[], 'pagination':{'has_more':False}})
        api=UploaderAPI('http://localhost','x',httpx.MockTransport(handler))
        try:
            await api.uploads(-1001,status=None)
            self.assertNotIn('status',seen[0].url.params)
        finally: await api.close()
