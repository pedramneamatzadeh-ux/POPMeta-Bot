import asyncio
import logging
import re

from telethon import events

from bot.config import Config

class SafeFormatter(logging.Formatter):
    """Never print Telegram bot credentials, including inside tracebacks."""
    def format(self, record):
        text = super().format(record)
        return re.sub(r'(?i)(/bot)\d+:[A-Za-z0-9_-]+', r'\1[REDACTED]', text)


def configure_logging():
    handler = logging.StreamHandler()
    handler.setFormatter(SafeFormatter('%(levelname)s:%(name)s:%(message)s'))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    # HTTPX INFO logs include the full Bot API URL, which contains the token.
    logging.getLogger('httpx').setLevel(logging.WARNING)
    logging.getLogger('httpcore').setLevel(logging.WARNING)

configure_logging()
log = logging.getLogger(__name__)

from bot.services.captions import Service, ChannelNotResolved

async def main():
    cfg = Config()
    service = Service(cfg)
    await service.client.start(bot_token=cfg.token)
    me = await service.client.get_me()
    if not me.bot: raise RuntimeError('BOT_SESSION must be authenticated as the bot; remove old user session path')
    service.client.add_event_handler(service.observe, events.NewMessage())

    from bot.application import build_application
    app = build_application(cfg, service)
    await app.initialize(); await app.start(); await app.updater.start_polling()
    task = asyncio.create_task(service.sync_loop())
    try:
        await asyncio.Event().wait()
    finally:
        task.cancel()
        await app.updater.stop(); await app.stop(); await app.shutdown(); await service.client.disconnect(); await service.api.close()

if __name__ == '__main__':
    try: asyncio.run(main())
    except KeyboardInterrupt: pass
