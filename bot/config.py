import os
from urllib.parse import urlsplit
from dotenv import load_dotenv

load_dotenv()

class Config:
    def __init__(self):
        self.token = os.environ['BOT_TOKEN']
        self.owner = int(os.environ['OWNER_ID'])
        self.api_id = int(os.environ['API_ID'])
        self.api_hash = os.environ['API_HASH']
        self.session = os.getenv('BOT_SESSION', 'popmeta_bot')
        self.api_url = os.environ['UPLOADER_API_URL'].rstrip('/')
        self.api_token = os.environ['UPLOADER_API_TOKEN']
        parsed = urlsplit(self.api_url)
        if parsed.username or parsed.password or parsed.query or parsed.fragment or not parsed.hostname:
            raise ValueError('Invalid UPLOADER_API_URL')
        if parsed.scheme != 'https' and not (parsed.scheme == 'http' and parsed.hostname in ('127.0.0.1', 'localhost', '::1')):
            raise ValueError('UPLOADER_API_URL requires HTTPS except on loopback')
        if not self.api_token:
            raise ValueError('UPLOADER_API_TOKEN required')
        self.interval = max(30, int(os.getenv('SYNC_SECONDS', '900')))
        self.delay = max(0.1, float(os.getenv('EDIT_DELAY_SECONDS', '1')))
