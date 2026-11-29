"""A single synchronous dispatcher per private database; clients enqueue asynchronously."""
from contextlib import closing, contextmanager
from dataclasses import asdict
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from .contracts import PRIORITY, SCHEMA, QWEN, ProviderRegistry, Scope, digest, plain, prompt

MAX_QUEUE, PER_CLIENT, SESSION_BUDGET = 32, 4, 48
TERMINAL = ('COMPLETED', 'CANCELLED', 'EXPIRED', 'REJECTED', 'FAILED', 'UNCERTAIN')


class Client:
    def __init__(self, manager, scope):
        self._manager, self._scope = manager, scope

    def submit(self, request):
        return self._manager._submit(self._scope, request)

    def result(self, identifier):
        return self._manager._read(self._scope, identifier)

    def status(self, identifier):
        return self.result(identifier)['state']

    def cancel(self, identifier):
        return self._manager._cancel(self._scope, identifier)

    def list_recent(self):
        with self._manager.db() as db:
            return [dict(r) for r in db.execute(
                'SELECT id,state,at FROM jobs WHERE domain=? ORDER BY rowid DESC LIMIT 32',
                (self._scope.domain,))]

    def subscribe_status(self, after=0):
        with self._manager.db() as db:
            return [dict(r) for r in db.execute(
                'SELECT seq,job,events.state,events.at FROM events JOIN jobs ON jobs.id=events.job '
                'WHERE domain=? AND seq>? ORDER BY seq LIMIT 64',
                (self._scope.domain, after))]


class Manager:
    def __init__(self, directory, authorize, provider=None, *, clock=time.time, monotonic=time.monotonic):
        self.directory = Path(directory).absolute()
        self.directory.mkdir(mode=0o700, exist_ok=True)
        if (self.directory.resolve() != self.directory or self.directory.stat().st_uid != os.getuid()
                or self.directory.stat().st_mode & 0o077):
            raise PermissionError('private operator-owned directory required')
        self.path = self.directory / 'model.sqlite3'
        if any(p.is_symlink() for p in self.directory.iterdir()):
            raise PermissionError('redirected service state')
        self.authorize = authorize
        self.registry = ProviderRegistry((provider,) if provider else ())
        selected = provider.capabilities if provider else QWEN
        self.provider = self.registry.select(selected.model, selected.pin)
        self.clock, self.mono = clock, monotonic
        fd = os.open(self.path, os.O_NOFOLLOW | os.O_CREAT | os.O_RDWR, 0o600)
        try:
            import stat
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_nlink != 1 or info.st_mode & 0o077):
                raise PermissionError('private model ledger required')
        finally:
            os.close(fd)
        with self.db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS jobs(
              id TEXT PRIMARY KEY, domain TEXT NOT NULL, session TEXT NOT NULL, principal TEXT NOT NULL,
              scope TEXT NOT NULL, key TEXT NOT NULL, task TEXT NOT NULL, prompt TEXT NOT NULL,
              input_sha TEXT NOT NULL, sources TEXT NOT NULL, pin TEXT NOT NULL, priority INTEGER NOT NULL,
              at REAL NOT NULL, deadline REAL NOT NULL, state TEXT NOT NULL, reason TEXT,
              cancel INTEGER DEFAULT 0, started REAL, start_mono REAL, ended REAL, end_mono REAL, result TEXT,
              UNIQUE(domain,key));
            CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, job TEXT NOT NULL, state TEXT, at REAL);
            CREATE TRIGGER IF NOT EXISTS immutable_model_event_update BEFORE UPDATE ON events
              BEGIN SELECT RAISE(ABORT,'immutable event'); END;
            CREATE TRIGGER IF NOT EXISTS immutable_model_event_delete BEFORE DELETE ON events
              BEGIN SELECT RAISE(ABORT,'immutable event'); END;
            CREATE TRIGGER IF NOT EXISTS sealed_model_result BEFORE UPDATE ON jobs
              WHEN old.state IN ('COMPLETED','CANCELLED','REJECTED','EXPIRED','FAILED','UNCERTAIN')
              AND old.ended IS NOT NULL BEGIN SELECT RAISE(ABORT,'sealed result'); END;
            CREATE TABLE IF NOT EXISTS slots(slot TEXT PRIMARY KEY, job TEXT UNIQUE NOT NULL);
            """)
        self.recover()

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=3, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA max_page_count=4096')
            db.execute('BEGIN IMMEDIATE')
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    @contextmanager
    def _worker(self):
        fd = os.open(self.directory/'worker.lock', os.O_NOFOLLOW | os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
            else:
                yield True
        finally:
            os.close(fd)

    def _state(self, db, job, state, reason=None):
        db.execute('UPDATE jobs SET state=?,reason=? WHERE id=?', (state, reason, job))
        db.execute('INSERT INTO events(job,state,at) VALUES(?,?,?)', (job, state, self.clock()))
        if state in TERMINAL:
            db.execute('UPDATE jobs SET ended=?,end_mono=? WHERE id=?', (self.clock(), self.mono(), job))

    def _repair(self, db):
        for row in db.execute("SELECT id FROM jobs WHERE state='RUNNING'").fetchall():
            self._state(db, row[0], 'UNCERTAIN', 'worker lost after dispatch fence')
        self._expire(db)

    def _expire(self, db):
        for row in db.execute("SELECT id FROM jobs WHERE state='QUEUED' AND deadline<=?", (self.clock(),)).fetchall():
            self._state(db, row[0], 'EXPIRED', 'NOT_RUN: deadline')

    def recover(self):
        with self._worker() as owned:
            if owned:
                with self.db() as db:
                    self._repair(db)

    def client(self, scope):
        if not isinstance(scope, Scope) or not self.authorize(scope):
            raise PermissionError('unverified commission')
        return Client(self, scope)

    def _submit(self, scope, request):
        if not self.authorize(scope):
            raise PermissionError('revoked commission')
        body = prompt(request, scope)
        plain(body, self.provider.capabilities.prompt_bytes)
        sources = json.dumps(request.sources)
        now = self.clock()
        with self.db() as db:
            self._expire(db)
            prior = db.execute('SELECT * FROM jobs WHERE domain=? AND key=?', (scope.domain, request.key)).fetchone()
            if prior:
                if (prior['input_sha'], prior['task'], prior['sources']) != (digest(body), request.task, sources):
                    raise ValueError('idempotency key conflict')
                return prior['id']
            if db.execute('SELECT count(*) FROM jobs').fetchone()[0] >= 4096:
                raise OverflowError('sealed ledger full; archive before further admission')
            job = uuid4().hex
            caps = self.provider.capabilities
            db.execute('INSERT INTO jobs(id,domain,session,principal,scope,key,task,prompt,input_sha,sources,pin,'
                       'priority,at,deadline,state) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (job, scope.domain, scope.session, scope.principal, json.dumps(asdict(scope)), request.key,
                        request.task, body, digest(body), sources, caps.pin, PRIORITY[scope.origin], now,
                        min(scope.deadline, now+90), 'SUBMITTED'))
            self._state(db, job, 'SUBMITTED')
            self._state(db, job, 'VALIDATED')
            total, own = db.execute("SELECT count(*),coalesce(sum(principal=?),0) FROM jobs "
                                    "WHERE state IN ('QUEUED','RUNNING')", (scope.principal,)).fetchone()
            charged = db.execute("SELECT count(*) FROM jobs WHERE session=? AND state!='REJECTED'",
                                 (scope.session,)).fetchone()[0]
            if scope.deadline <= now:
                self._state(db, job, 'EXPIRED', 'NOT_RUN: deadline')
            elif total >= MAX_QUEUE or own >= PER_CLIENT or charged > SESSION_BUDGET:
                self._state(db, job, 'REJECTED', 'NOT_RUN: quota')
            else:
                self._state(db, job, 'QUEUED')
            return job

    def _read(self, scope, job):
        with self.db() as db:
            self._expire(db)
            row = db.execute('SELECT id,state,reason,input_sha,pin,at,started,start_mono,ended,end_mono,result FROM jobs '
                             'WHERE domain=? AND id=?', (scope.domain, job)).fetchone()
            if not row:
                raise KeyError(job)
            record = dict(row)
            record['result'] = json.loads(row['result']) if row['result'] else None
            return record

    def _cancel(self, scope, job):
        with self.db() as db:
            row = db.execute('SELECT state FROM jobs WHERE domain=? AND id=?', (scope.domain, job)).fetchone()
            if not row:
                raise KeyError(job)
            if row[0] == 'QUEUED':
                self._state(db, job, 'CANCELLED', 'NOT_RUN: client cancelled')
            elif row[0] == 'RUNNING':
                db.execute('UPDATE jobs SET cancel=1 WHERE id=?', (job,))

    def health(self):
        with self.db() as db:
            self._expire(db)
            last = db.execute("SELECT pin,result FROM jobs WHERE state='COMPLETED' ORDER BY ended DESC LIMIT 1").fetchone()
            return dict(schema=SCHEMA, capabilities=asdict(self.provider.capabilities), counts=dict(
                db.execute('SELECT state,count(*) FROM jobs GROUP BY state')), queue_limit=MAX_QUEUE,
                per_client=PER_CLIENT, session_budget=SESSION_BUDGET, workers=1,
                last_model=last['pin'] if last else None,
                last_cleanup=json.loads(last['result'])['cleanup'] if last else None,
                admission='reserved catalog slot required' if self.provider.capabilities == QWEN else 'development fixture')

    def dispatch(self, *, reserved=None, exact_id=None, origin=None):
        """Host-only. The finite native callback may take only its exact question."""
        adapter = reserved or self.provider
        with self._worker() as owned:
            if not owned:
                return None
            with self.db() as db:
                self._repair(db)
                row = db.execute("SELECT * FROM jobs WHERE state='QUEUED' AND pin=? AND (? IS NULL OR id=?) AND (? IS NULL OR priority=?) "
                                 "ORDER BY max(0,priority-cast((?-at)/5 AS integer)),at,rowid LIMIT 1",
                                 (adapter.capabilities.pin, exact_id, exact_id, origin, PRIORITY.get(origin), self.clock())).fetchone()
                if not row:
                    return None
                job = dict(row)
                job['sources'] = json.loads(job['sources'])
                fields = json.loads(job['scope'])
                fields['sources'] = tuple(fields['sources'])
                scope = Scope(**fields)
                jid = job['id']
                self._state(db, jid, 'ADMISSION_PENDING')
                try:
                    allowed = (self.authorize(scope) and job['pin'] == adapter.capabilities.pin
                               and (job['pin'] != QWEN.pin or reserved is not None)
                               and adapter.admit(job))
                except (OSError, ValueError, RuntimeError):
                    allowed = False
                if not allowed:
                    self._state(db, jid, 'REJECTED', 'NOT_RUN: commission, provider or native admission unavailable')
                    return jid
                if reserved is not None:
                    uncertain = db.execute("SELECT 1 FROM jobs JOIN slots ON jobs.id=slots.job "
                                           "WHERE state='UNCERTAIN' LIMIT 1").fetchone()
                    if uncertain or db.execute('SELECT 1 FROM slots WHERE slot=?', (reserved.slot,)).fetchone():
                        self._state(db, jid, 'REJECTED', 'NOT_RUN: slot consumed')
                        return jid
                    db.execute('INSERT INTO slots VALUES(?,?)', (reserved.slot, jid))
                self._state(db, jid, 'ADMITTED')
                self._state(db, jid, 'RUNNING')
                start = self.mono()
                end = start + min(90 if reserved else 30, job['deadline'] - self.clock())
                db.execute('UPDATE jobs SET started=?,start_mono=? WHERE id=?', (self.clock(), start, jid))

            def check():
                with self.db() as db:
                    cancelled = db.execute('SELECT cancel FROM jobs WHERE id=?', (jid,)).fetchone()[0]
                if cancelled or not self.authorize(scope) or self.clock() >= job['deadline'] or self.mono() >= end:
                    raise InterruptedError('dispatch fenced')

            try:
                check()
                answer = adapter.execute(job, check)
                check()
                if answer.pin != job['pin']:
                    raise ValueError('model identity changed')
                plain(answer.answer, adapter.capabilities.output_bytes)
                structured = None
                try:
                    data = json.loads(answer.answer)
                except ValueError:
                    data = None  # Retain bounded plain text as an explicitly unparsed proposal.
                if isinstance(data, dict):
                    citation = data.get('citations', [data['citation']] if 'citation' in data else [])
                    # Discovery's exact native prompt contains its approved reference IDs.
                    permitted = job['sources']
                    if job['task'] == 'discovery-catalog':
                        permitted = [item[0] for item in json.loads(job['prompt'].split(' Data: ', 1)[1])['sources']]
                    if not isinstance(citation, list) or not all(isinstance(x, str) and x in permitted for x in citation):
                        raise ValueError('unscoped model citation')
                    structured = {k:v for k,v in data.items() if k in ('hypothesis','uncertainty','citations','citation')}
                packet = dict(schema=SCHEMA, structured=structured, trust='unverified proposal', template=job['task']+'-v1',
                              model=adapter.capabilities.model, pin=answer.pin, sources=job['sources'],
                              answer=answer.answer, input_sha=job['input_sha'], output_sha=digest(answer.answer),
                              cleanup=plain(answer.cleanup, 160), receipt=plain(answer.receipt, 160),
                              metrics=answer.metrics)
                packed = json.dumps(packet, allow_nan=False)
                if len(packed.encode()) > 16384:
                    raise ValueError('oversize receipt')
                with self.db() as db:
                    if db.execute('SELECT cancel FROM jobs WHERE id=?', (jid,)).fetchone()[0]:
                        raise InterruptedError('late cancellation')
                    db.execute('UPDATE jobs SET result=? WHERE id=?', (packed, jid))
                    self._state(db, jid, 'COMPLETED')
            except Exception as exc:
                with self.db() as db:
                    self._state(db, jid, 'UNCERTAIN' if reserved or isinstance(exc, (InterruptedError, OSError))
                                else 'FAILED', type(exc).__name__)
            return jid


def inspect_status(directory):
    """Read-only projection; inspecting a new notebook creates no service state."""
    from learning.discovery.journal import private_file
    path = Path(directory).absolute() / 'model.sqlite3'
    report = dict(schema=SCHEMA, counts={}, workers=1, queue_limit=MAX_QUEUE, per_client=PER_CLIENT,
                  session_budget=SESSION_BUDGET, last_model=None, last_cleanup=None,
                  native_admission='requires independent G2')
    if not path.exists():
        return report
    if path.resolve() != path:
        raise PermissionError('redirected service state')
    private_file(path)
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)) as db:
        report['counts'] = dict(db.execute('SELECT state,count(*) FROM jobs GROUP BY state'))
        last = db.execute("SELECT pin,result FROM jobs WHERE state='COMPLETED' ORDER BY ended DESC LIMIT 1").fetchone()
        if last:
            result = json.loads(last[1])
            report.update(last_model=last[0], last_cleanup=dict(state=result['cleanup'], receipt=result['receipt']))
    return report
