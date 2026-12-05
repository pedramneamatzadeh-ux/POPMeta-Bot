"""Telegram handler registration."""
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters
from .handlers.management import build_handlers


def build_application(cfg, service, jobs):
    application = Application.builder().token(cfg.token).concurrent_updates(16).build()
    menu, text_menu, callback = build_handlers(cfg, service, jobs)
    application.add_handler(CommandHandler('start', menu))
    application.add_handler(CallbackQueryHandler(callback))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_menu))
    return application
