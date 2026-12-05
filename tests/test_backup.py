import os
import sqlite3
import tempfile
import unittest
from bot.backup import backup

class BackupTests(unittest.TestCase):
    def test_consistent_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst = os.path.join(d,'db'), os.path.join(d,'backup')
            with sqlite3.connect(src) as db:
                db.execute('CREATE TABLE data (v INTEGER)')
                db.execute('INSERT INTO data VALUES (42)')
            backup(src,dst)
            with sqlite3.connect(dst) as db:
                self.assertEqual(db.execute('SELECT v FROM data').fetchone()[0],42)
            self.assertEqual(os.stat(dst).st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError): backup(src,dst)
    def test_missing_source_cleans_target(self):
        with tempfile.TemporaryDirectory() as d:
            dest=os.path.join(d,'backup')
            with self.assertRaises(sqlite3.OperationalError): backup(os.path.join(d,'missing'), dest)
            self.assertFalse(os.path.exists(dest))
