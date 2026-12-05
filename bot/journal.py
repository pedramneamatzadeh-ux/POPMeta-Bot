"""Durable write-ahead journal: persist before each Telegram edit."""
import sqlite3

class Journal:
    def __init__(self, path='popmeta.db'):
        self.db = sqlite3.connect(path)
        self.db.execute('''CREATE TABLE IF NOT EXISTS edits (chat INTEGER, msg INTEGER, original TEXT NOT NULL,
            entities BLOB NOT NULL, last TEXT NOT NULL, pending TEXT, PRIMARY KEY(chat,msg))''')
        self.db.execute('CREATE TABLE IF NOT EXISTS enabled (chat INTEGER PRIMARY KEY)')
        self.db.execute('CREATE TABLE IF NOT EXISTS observed (chat INTEGER, msg INTEGER, PRIMARY KEY(chat,msg))')
        self.db.commit()
    def enabled(self, chat):
        return bool(self.db.execute('SELECT 1 FROM enabled WHERE chat=?', (chat,)).fetchone())
    def set_enabled(self, chat, enabled):
        self.db.execute('INSERT OR IGNORE INTO enabled VALUES (?)' if enabled else 'DELETE FROM enabled WHERE chat=?', (chat,))
        self.db.commit()
    def get(self, chat, msg):
        return self.db.execute('SELECT original,entities,last,pending FROM edits WHERE chat=? AND msg=?', (chat,msg)).fetchone()
    def prepare(self, chat, msg, original, entities, desired):
        self.db.execute('INSERT INTO edits VALUES (?,?,?,?,?,?) ON CONFLICT(chat,msg) DO UPDATE SET pending=excluded.pending', (chat,msg,original,entities,original,desired))
        self.db.commit()
    def complete(self, chat, msg):
        self.db.execute('UPDATE edits SET last=pending,pending=NULL WHERE chat=? AND msg=?', (chat,msg)); self.db.commit()
    def delete(self, chat, msg):
        self.db.execute('DELETE FROM edits WHERE chat=? AND msg=?', (chat,msg)); self.db.commit()
    def entries(self, chat):
        return self.db.execute('SELECT msg,original,entities,last,pending FROM edits WHERE chat=? ORDER BY msg', (chat,)).fetchall()

    def observe(self, chat, msg):
        self.db.execute('INSERT OR IGNORE INTO observed VALUES (?,?)', (chat,msg)); self.db.commit()
    def observed(self, chat):
        return [x[0] for x in self.db.execute('SELECT msg FROM observed WHERE chat=? ORDER BY msg', (chat,))]
