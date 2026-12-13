#!/usr/bin/env python3
"""Optional Telegram process; consumes the collector's snapshot without fetching sites."""
from contextlib import ExitStack
import json
import logging
import os
from pathlib import Path
import signal
import threading
import time
import bot
import db as pgdb
from publication import Publications
from service_state import ServiceState
from signals import source_name

LOG=logging.getLogger('publisher')


def run_cycle(state,publications):
    state.heartbeat('publisher')
    snapshot=Path('data/feed-snapshot.json')
    if not snapshot.exists() or time.time()-snapshot.stat().st_mtime>3600:
        state.heartbeat('publisher',status='waiting_for_fresh_snapshot')
        return
    cfg=json.loads(Path('config.json').read_text())
    enabled={s['id'] for s in cfg['feeds'] if s.get('enabled',True)}
    posts=[p for p in json.loads(snapshot.read_text()) if p.get('source')!='site' or p.get('source_id') in enabled]
    groups=bot.select(posts,cfg,time.time())
    data=publications.load()['data']
    ranks={(p['source_name'],p['title']):p['score'] for p in data['items']}
    groups.sort(key=lambda pair:-ranks.get((source_name(pair[0]),pair[0]['title']),0))
    with pgdb.connect() as conn:
        bot.publish(conn,groups,cfg)


def record_failure(state):
    blocked=False
    try:
        with pgdb.connect() as conn:
            blocked=bool(conn.execute("SELECT 1 FROM deliveries WHERE status='pending'").fetchone())
    except Exception:
        LOG.exception('publisher_pending_check_failed')
    try:state.heartbeat('publisher',status='blocked' if blocked else 'error')
    except Exception:LOG.exception('publisher_heartbeat_failed')


def main():
    logging.basicConfig(level=os.getenv('LOG_LEVEL','INFO'),format='%(asctime)s %(levelname)s %(name)s %(message)s')
    bot.load_env()
    for key in ('TELEGRAM_BOT_TOKEN','TELEGRAM_CHAT_ID'):
        if not os.getenv(key):raise SystemExit(f'Set {key} before enabling the telegram profile')
    stop=threading.Event()
    for sig in (signal.SIGINT,signal.SIGTERM):signal.signal(sig,lambda *_:stop.set())
    state=ServiceState();publications=Publications()
    with ExitStack() as stack:
        try:process_lock=stack.enter_context(pgdb.advisory_lock('publisher:process',blocking=False))
        except BlockingIOError:raise SystemExit('Another Telegram publisher is running') from None
        while not stop.is_set():
            if not process_lock.alive():
                LOG.error('publisher_lock_lost')
                raise SystemExit(1)
            try:run_cycle(state,publications)
            except Exception:
                LOG.exception('publication_failed')
                record_failure(state)
            stop.wait(15)
        try:state.heartbeat('publisher',status='stopped')
        except Exception:LOG.exception('publisher_heartbeat_failed')


if __name__=='__main__':main()
