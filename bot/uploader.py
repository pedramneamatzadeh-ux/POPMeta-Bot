"""Read-only client for Uploader R44 API. No partial results on failure."""
import httpx

class UploaderAPI:
    def __init__(self, url, token, transport=None):
        self.http = httpx.AsyncClient(base_url=url + '/', headers={'Authorization': 'Bearer ' + token},
                                      timeout=30, follow_redirects=False, transport=transport)
    async def close(self):
        await self.http.aclose()
    async def channels(self):
        response = await self.http.get('v1/channels')
        response.raise_for_status()
        data = response.json()
        if not isinstance(data.get('channels'), list): raise ValueError('Invalid channels response')
        return data['channels']
    async def uploads(self, chat, status="active"):
        result, cursor, seen = [], None, set()
        while True:
            params = {'channel_chat_id': str(chat), 'limit': 200}
            if status is not None: params['status'] = status
            if cursor: params['cursor'] = cursor
            response = await self.http.get('v1/uploads', params=params)
            response.raise_for_status()
            data = response.json()
            if not isinstance(data.get('items'), list) or not isinstance(data.get('pagination'), dict):
                raise ValueError('Invalid uploads response')
            if any(not isinstance(item, dict) for item in data['items']):
                raise ValueError('Invalid upload record')
            result.extend(data['items'])
            page = data['pagination']
            if not isinstance(page.get('has_more'), bool):
                raise ValueError('Invalid pagination flag')
            if not page['has_more']: return result
            cursor = page.get('next_cursor')
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                raise ValueError('Invalid or repeated pagination cursor')
            seen.add(cursor)
