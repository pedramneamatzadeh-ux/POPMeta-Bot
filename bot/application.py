"""Telegram handler registration."""
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters
from .handlers.management import build_handlers


def build_application(cfg, service, jobs):
    application = Application.builder().token(cfg.token).concurrent_updates(16).build()
    menu, text_menu, callback = build_handlers(cfg, service, jobs)
    application.add_handler(CommandHandler('start', menu))
    application.add_handler(CallbackQueryHandler(callback))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_menu))

    async def channel_post(update, context):
        message = update.channel_post
        if not message or not any(getattr(message, attr, None) for attr in ('document', 'video', 'audio', 'animation', 'voice', 'video_note')):
            return
        await service.observe_id(message.chat_id, message.message_id)

    application.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST, channel_post, block=False))
    return application
