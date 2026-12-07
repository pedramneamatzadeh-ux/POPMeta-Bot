"""Durable write-ahead journal: persist before each Telegram edit."""
import sqlite3

class Journal:
    def __init__(self, path='popmeta.db'):
        self.db = sqlite3.connect(path)
        self.db.execute('''CREATE TABLE IF NOT EXISTS edits (chat INTEGER, msg INTEGER, original TEXT NOT NULL,
            entities BLOB NOT NULL, last TEXT NOT NULL, pending TEXT, PRIMARY KEY(chat,msg))''')
        self.db.execute('CREATE TABLE IF NOT EXISTS enabled (chat INTEGER PRIMARY KEY)')
        self.db.execute('CREATE TABLE IF NOT EXISTS observed (chat INTEGER, msg INTEGER, PRIMARY KEY(chat,msg))')
        self.db.execute('CREATE TABLE IF NOT EXISTS monitor_state (chat INTEGER PRIMARY KEY, last_attempt REAL NOT NULL DEFAULT 0)')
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

    def monitor_due(self, now, interval):
        return self.db.execute("""SELECT e.chat FROM enabled e
            LEFT JOIN monitor_state m ON m.chat=e.chat
            WHERE COALESCE(m.last_attempt,0) <= ?
            ORDER BY COALESCE(m.last_attempt,0), e.chat LIMIT 1""", (now-interval,)).fetchone()

    def mark_monitor_attempt(self, chat, when):
        self.db.execute('INSERT INTO monitor_state(chat,last_attempt) VALUES(?,?) ON CONFLICT(chat) DO UPDATE SET last_attempt=excluded.last_attempt', (chat,when))
        self.db.commit()

    def init_jobs(self):
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT, chat INTEGER NOT NULL,
                kind TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP, error TEXT
            );
            CREATE TABLE IF NOT EXISTS job_items (
                job INTEGER NOT NULL, msg INTEGER NOT NULL, meta TEXT,
                state TEXT NOT NULL DEFAULT 'pending', result TEXT,
                PRIMARY KEY(job, msg), FOREIGN KEY(job) REFERENCES jobs(id)
            );
            CREATE TABLE IF NOT EXISTS discovery (
                job INTEGER PRIMARY KEY, next_id INTEGER NOT NULL, max_id INTEGER NOT NULL, found INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_jobs_chat ON jobs(chat, id DESC);
            CREATE INDEX IF NOT EXISTS idx_job_items_state ON job_items(job, state, msg);
        ''')
        # A process restart never silently resumes a potentially destructive job.
        self.db.execute("DELETE FROM enabled WHERE chat IN (SELECT chat FROM jobs WHERE status IN ('running','queued','paused'))")
        self.db.execute("UPDATE jobs SET status='paused',error='interrupted',updated_at=CURRENT_TIMESTAMP WHERE status IN ('running','queued')")
        self.db.commit()

    def active_job(self, chat):
        return self.db.execute("SELECT id,kind,status,error FROM jobs WHERE chat=? AND status IN ('queued','running','paused') ORDER BY id DESC LIMIT 1", (chat,)).fetchone()

    def global_active_job(self, except_id=None):
        return self.db.execute("SELECT id,chat,kind,status FROM jobs WHERE status IN ('queued','running','paused') AND id != COALESCE(?, -1) ORDER BY id DESC LIMIT 1", (except_id,)).fetchone()

    def job(self, job_id):
        return self.db.execute('SELECT id,chat,kind,status,error FROM jobs WHERE id=?', (job_id,)).fetchone()

    def latest_job(self, chat):
        return self.db.execute('SELECT id,kind,status,error FROM jobs WHERE chat=? ORDER BY id DESC LIMIT 1', (chat,)).fetchone()

    def create_job(self, chat, kind, items, discovery_end=None):
        # Insert snapshot and job atomically; partial preparation cannot be executed.
        with self.db:
            if self.global_active_job():
                raise ValueError('active job exists')
            cur = self.db.execute("INSERT INTO jobs(chat,kind,status) VALUES (?,?,'queued')", (chat,kind))
            job_id = cur.lastrowid
            if discovery_end is not None:
                self.db.execute('INSERT INTO discovery(job,next_id,max_id) VALUES (?,1,?)', (job_id,discovery_end))
            # Retain a bounded history; never prune active/paused jobs.
            old = [r[0] for r in self.db.execute(
                "SELECT id FROM jobs WHERE chat=? AND status IN ('completed','cancelled') ORDER BY id DESC LIMIT -1 OFFSET 4", (chat,))]
            for previous in old:
                self.db.execute('DELETE FROM discovery WHERE job=?', (previous,))
                self.db.execute('DELETE FROM job_items WHERE job=?', (previous,))
                self.db.execute('DELETE FROM jobs WHERE id=?', (previous,))
            self.db.executemany('INSERT INTO job_items(job,msg,meta,state,result) VALUES (?,?,?,?,?)',
                ((job_id, msg, meta, state, result) for msg,meta,state,result in items))
        return job_id

    def job_status(self, job_id, status, error=None):
        self.db.execute('UPDATE jobs SET status=?,error=?,updated_at=CURRENT_TIMESTAMP WHERE id=?', (status,error,job_id)); self.db.commit()

    def pending_items(self, job_id, limit=50):
        return self.db.execute("SELECT msg,meta FROM job_items WHERE job=? AND state='pending' ORDER BY msg LIMIT ?", (job_id,limit)).fetchall()

    def finish_item(self, job_id, msg, result):
        state = 'done' if result in ('edited','skipped','restored') else 'failed'
        self.db.execute("UPDATE job_items SET state=?,result=? WHERE job=? AND msg=? AND state='pending'", (state,result,job_id,msg)); self.db.commit()

    def job_summary(self, job_id):
        discovery = self.discovery_progress(job_id)
        if discovery:
            next_id, maximum, found = discovery
            return {'total': maximum, 'pending': max(0, maximum-next_id+1), 'failed': 0, 'counts': {'discovered': found}}
        rows = self.db.execute('SELECT state, result, COUNT(*) FROM job_items WHERE job=? GROUP BY state,result', (job_id,)).fetchall()
        total = sum(row[2] for row in rows)
        pending = sum(row[2] for row in rows if row[0] == 'pending')
        failed = sum(row[2] for row in rows if row[0] == 'failed')
        counts = {r: n for _,r,n in rows if r is not None}
        return {'total':total, 'pending':pending, 'failed':failed, 'counts':counts}

    def job_failures(self, job_id, limit=30):
        return self.db.execute("SELECT msg,result FROM job_items WHERE job=? AND state='failed' ORDER BY msg LIMIT ?", (job_id,limit)).fetchall()

    def retry_failed(self, job_id):
        with self.db:
            self.db.execute("UPDATE job_items SET state='pending',result=NULL WHERE job=? AND state='failed'", (job_id,))

    def suspended_jobs(self, chat):
        return self.db.execute("SELECT id,kind,status,error FROM jobs WHERE chat=? AND status='suspended' ORDER BY id DESC", (chat,)).fetchall()

    def discovery_progress(self, job):
        return self.db.execute('SELECT next_id,max_id,found FROM discovery WHERE job=?', (job,)).fetchone()

    def record_discovery(self, job, chat, next_id, found):
        # Cursor and discovered IDs advance together, even across power loss.
        with self.db:
            self.db.executemany('INSERT OR IGNORE INTO observed(chat,msg) VALUES (?,?)', ((chat,mid) for mid in found))
            self.db.execute('UPDATE discovery SET next_id=?,found=found+? WHERE job=?', (next_id,len(found),job))
