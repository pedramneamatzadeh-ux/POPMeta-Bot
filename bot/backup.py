"""Create a consistent SQLite backup while the bot is running.

Usage: python -m bot.backup /secure/path/backup.db
"""
import os
import sqlite3
import sys
from pathlib import Path


def backup(source, destination):
    source_path, target = Path(source).resolve(), Path(destination).resolve()
    if source_path == target:
        raise ValueError('Source and destination must be different')
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    try:
        with sqlite3.connect(source_path.as_uri() + '?mode=ro', uri=True) as src:
            with sqlite3.connect(str(target)) as dst:
                src.backup(dst)
                check = dst.execute('PRAGMA integrity_check').fetchone()[0]
                if check != 'ok': raise RuntimeError('Backup integrity check failed')
    except BaseException:
        target.unlink(missing_ok=True)
        raise

if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: python -m bot.backup /secure/path/new-backup.db')
    backup('popmeta.db', sys.argv[1])
    print('Backup created and integrity checked.')
