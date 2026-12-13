from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import db
import ops
import publisher
from service_state import ServiceState
from db_test import use_schema


class MigrationTests(unittest.TestCase):
    def test_news_identity_continues_after_imported_positions(self):
        use_schema(self)
        with tempfile.TemporaryDirectory() as directory:
            source=Path(directory)
            with sqlite3.connect(source/'news.sqlite3') as conn:
                conn.execute('CREATE TABLE news (key TEXT PRIMARY KEY,payload TEXT NOT NULL,first_seen REAL NOT NULL,last_seen REAL NOT NULL)')
                conn.execute("INSERT INTO news VALUES ('old','{}',1,2)")
            ops.migrate_sqlite(source)
        with db.connect() as conn:
            row=conn.execute("INSERT INTO news (key,payload,first_seen,last_seen) VALUES ('new','{}',3,4) RETURNING position").fetchone()
        self.assertEqual(row['position'],2)

    def test_advisory_lock_detects_closed_connection(self):
        use_schema(self)
        with db.advisory_lock('test:liveness',blocking=False) as lock:
            self.assertTrue(lock.alive())
            lock._conn.close()
            self.assertFalse(lock.alive())

    def test_service_state_status_uses_single_connection(self):
        use_schema(self)
        state=ServiceState()
        state.heartbeat('collector')
        calls=0
        original=db.raw_connect
        def counted():
            nonlocal calls
            calls+=1
            return original()
        with patch('db.raw_connect',side_effect=counted):
            status=state.status()
        self.assertEqual(calls,1)
        self.assertEqual(status['collector']['status'],'running')

    def test_publisher_record_failure_handles_pending_and_db_outage(self):
        use_schema(self)
        state=ServiceState()
        publisher.record_failure(state)
        self.assertEqual(state.get('heartbeat:publisher')['status'],'error')
        with db.connect() as conn:
            conn.execute("INSERT INTO deliveries(status,created) VALUES ('pending',1)")
        publisher.record_failure(state)
        self.assertEqual(state.get('heartbeat:publisher')['status'],'blocked')
        with patch('db.connect',side_effect=RuntimeError('postgres down')),self.assertLogs('publisher',level='ERROR'):
            publisher.record_failure(state)
