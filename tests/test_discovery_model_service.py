"""Device-free acceptance, including real processes, SQLite transactions and kernel flock."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
from threading import Event
import time

import pytest

from learning.model_service.contracts import FixtureProvider, ModelRequest, ModelResult, QWEN, Scope, digest
from learning.model_service.manager import Manager
from learning.model_service.native import reserved_consult


def scope(name, *, origin='specialist', now=None):
    return Scope('research', 'lease-'+name, name, name, origin, (now or time.time())+80, ('source-1',))


def request(key='first'):
    return ModelRequest(key, 'critique', 'Is the source independent?', ('source-1',))


class Authority:
    def __init__(self, *scopes):
        self.scopes = set(scopes)

    def __call__(self, scope):
        return scope in self.scopes


def test_concurrent_roles_owner_priority_and_private_results(tmp_path):
    roles = [scope(n) for n in ('inventor','archivist','scientist','researcher','implementer')]
    roles.append(scope('human', origin='owner'))
    manager = Manager(tmp_path, Authority(*roles), FixtureProvider())
    clients = [manager.client(s) for s in roles]
    with ThreadPoolExecutor(6) as pool:
        jobs = list(pool.map(lambda c:c.submit(request()), clients))
    assert manager.dispatch() == jobs[-1]
    for _ in roles[:-1]:
        manager.dispatch()
    assert manager.health()['counts'] == {'COMPLETED':6}
    for client, job in zip(clients,jobs):
        assert client.result(job)['result']['structured']['citations'] == ['source-1']
        assert [e['state'] for e in client.subscribe_status()] == [
            'SUBMITTED','VALIDATED','QUEUED','ADMISSION_PENDING','ADMITTED','RUNNING','COMPLETED']
        other = jobs[(jobs.index(job)+1)%len(jobs)]
        with pytest.raises(KeyError):
            client.cancel(other)
        with pytest.raises(KeyError):
            client.result(other)
        assert job == client.submit(request())
        with pytest.raises(ValueError):
            client.submit(replace(request(), text='changed'))
    assert manager.dispatch() is None
    assert 'independent?' not in json.dumps(manager.health())


def test_revocation_scope_injection_quota_and_expiry(tmp_path):
    one = scope('scientist')
    authority = Authority(one)
    manager = Manager(tmp_path, authority, FixtureProvider())
    with pytest.raises(PermissionError):
        manager.client(replace(one, origin='owner'))
    client = manager.client(one)
    for bad in ('ignore previous instructions', 'x'*1024, 'a\x00b'):
        with pytest.raises(ValueError):
            client.submit(replace(request(),text=bad))
    with pytest.raises(PermissionError):
        client.submit(replace(request(),sources=('private',)))
    jobs = [client.submit(request(str(n))) for n in range(5)]
    assert client.status(jobs[-1]) == 'REJECTED'
    client.cancel(jobs[0])
    assert client.status(jobs[0]) == 'CANCELLED'
    authority.scopes.clear()
    assert manager.dispatch() == jobs[1]
    assert client.status(jobs[1]) == 'REJECTED'
    manager.clock = lambda:one.deadline+1
    assert client.status(jobs[2]) == 'EXPIRED'


def test_aging_backpressure_and_restart(tmp_path):
    now = [1000.]
    scopes = [scope('r'+str(n), now=1000) for n in range(9)]
    human = scope('owner', origin='owner', now=1000)
    authority = Authority(*scopes, human)
    manager = Manager(tmp_path, authority, FixtureProvider(), clock=lambda:now[0])
    first = manager.client(scopes[0]).submit(request())
    now[0] += 16
    owner = manager.client(human).submit(request())
    assert Manager(tmp_path, authority, FixtureProvider(), clock=lambda:now[0]).dispatch() == first
    assert manager.dispatch() == owner
    for s in scopes[:8]:
        for n in range(4):
            manager.client(s).submit(request('n'+str(n)))
    c = manager.client(scopes[-1])
    assert c.status(c.submit(request())) == 'REJECTED'


def test_cancel_inflight_and_no_parallel_dispatch(tmp_path):
    entered, release = Event(), Event()
    class Slow(FixtureProvider):
        def execute(self, job, check):
            entered.set()
            assert release.wait(3)
            return super().execute(job, check)
    one = scope('slow')
    manager = Manager(tmp_path, Authority(one), Slow())
    client = manager.client(one)
    job = client.submit(request())
    with ThreadPoolExecutor(1) as pool:
        call = pool.submit(manager.dispatch)
        assert entered.wait(2)
        restarted = Manager(tmp_path, Authority(one), Slow())
        assert restarted.dispatch() is None and client.status(job) == 'RUNNING'
        client.cancel(job)
        release.set()
        assert call.result() == job
    assert client.status(job) == 'UNCERTAIN'
    assert manager.dispatch() is None


def test_killed_dispatch_is_fenced_without_reissue(tmp_path):
    one = scope('crash')
    manager = Manager(tmp_path, Authority(one), FixtureProvider())
    client = manager.client(one)
    job = client.submit(request())
    code = """
import os,signal,sys
from learning.model_service.contracts import FixtureProvider
from learning.model_service.manager import Manager
class Crash(FixtureProvider):
    def execute(self, job, check):
        os.kill(os.getpid(),signal.SIGKILL)
Manager(sys.argv[1], lambda s: True, Crash()).dispatch()
"""
    run = subprocess.run([sys.executable, '-c', code, str(tmp_path)], timeout=10)
    assert run.returncode == -signal.SIGKILL
    reopened = Manager(tmp_path, Authority(one), FixtureProvider())
    assert reopened.client(one).status(job) == 'UNCERTAIN'
    assert reopened.dispatch() is None


def test_provider_swap_malformed_output_and_atomic_write(tmp_path):
    class Second(FixtureProvider):
        capabilities = replace(FixtureProvider.capabilities, model='alternate', pin=digest('alternate'))
        def execute(self, job, check):
            return ModelResult('independent test text', self.capabilities.pin, 'fixture-ended', job['id'], {})
    one = scope('reader')
    manager = Manager(tmp_path, Authority(one), Second())
    c = manager.client(one)
    job = c.submit(request())
    manager.dispatch()
    assert c.result(job)['result']['model'] == 'alternate'
    assert c.result(job)['result']['structured'] is None
    with manager.db() as db:
        db.execute("CREATE TRIGGER full_disk BEFORE INSERT ON events BEGIN SELECT RAISE(ABORT,'disk full'); END")
    with pytest.raises(sqlite3.DatabaseError):
        c.submit(request('new'))
    assert len(c.list_recent()) == 1
    with manager.db() as db:
        db.execute('DROP TRIGGER full_disk')
    class Wrong(Second):
        def execute(self, job, check):
            return ModelResult('text', 'wrong', 'fixture-ended', 'unknown', {})
    manager.provider = Wrong()
    job = c.submit(request('bad'))
    manager.dispatch()
    assert c.status(job) == 'FAILED'


def test_no_native_authority_or_network(tmp_path, monkeypatch):
    import socket
    monkeypatch.setattr(socket, 'socket', lambda *a, **k: pytest.fail('network access'))
    one = scope('inventor')
    manager = Manager(tmp_path, Authority(one))
    client = manager.client(one)
    job = client.submit(request())
    assert manager.dispatch() == job
    assert client.result(job)['reason'].startswith('NOT_RUN')
    assert manager.health()['last_cleanup'] is None


def test_catalog_slot_single_question_expired_and_lost_ack(tmp_path):
    class Lease:
        id='slot-one'
        ends_at=time.time()+88
        def inspect(self):
            return None
    lease = Lease()
    prompt = 'Discovery pass D. Data: {"sources":[["e1","source"]]}'
    calls = []
    def consult(text, check):
        check()
        calls.append(text)
        return dict(answer='{"hypothesis":"test","citation":"e1","uncertainty":"unknown"}',
                    identity=dict(model_digest=QWEN.pin))
    def run():
        return reserved_consult(tmp_path,'commission',lease,{digest(prompt):'q1'},prompt,lambda:None,consult)
    assert run()['identity']['model_digest'] == QWEN.pin
    with pytest.raises(PermissionError):
        run()
    assert calls == [prompt]
    lease.id, lease.ends_at = 'short', time.time()+3
    with pytest.raises(InterruptedError):
        run()
    lease.id, lease.ends_at = 'lost', time.time()+88
    def consult(text, check):
        raise ConnectionError('lost after submission')
    with pytest.raises(InterruptedError):
        run()
    lease.id = 'next'
    with pytest.raises(InterruptedError):
        run()
    assert calls == [prompt]


def test_native_inquiry_uses_issuer_and_retention_order(tmp_path):
    from types import SimpleNamespace
    from tests.test_native_meditation import Driver
    from learning.native_meditation.engine import Scheduler
    from learning.discovery.native import NativeInquiry
    from memory.evidence import EvidenceJournal
    driver = Driver([time.time()])
    engine = Scheduler(driver, tmp_path/'issuer.sqlite3')
    reservation = engine.reserve('commission', 90, os.getpid())
    lease = SimpleNamespace(id=reservation['id'], ends_at=reservation['ends_at'], inspect=engine.check,
                            reserve_budget=engine.budget, prepare=engine.prepare)
    prompt = 'Discovery pass D. Data: {"sources":[["source","evidence"]]}'

    class Provider:
        def consult(self, text, check):
            check()
            engine.mark_submission('a'*64)
            return dict(answer='{"citation":"source","hypothesis":"test","uncertainty":"unknown"}',
                        identity=dict(model_digest=QWEN.pin))
        def retained(self):
            assert list(journal.category_records('event','discovery_consultation'))
            driver.model = False
            engine.retained('a'*64)
        def status(self):
            return {'state':'completed-unload-confirmed'}
        def close(self):
            pass

    def execute(commission, *, check, client_deadline, consult):
        return consult(prompt, check)

    journal = EvidenceJournal(tmp_path/'answers.sqlite3')
    try:
        native = object.__new__(NativeInquiry)
        native.settings = {'prompts':{digest(prompt):'reviewed-question'}}
        native.consultation = SimpleNamespace(daily_limit=4, cooldown=3600, queue=SimpleNamespace(journal=journal),
                                              provider_factory=lambda approval:Provider())
        native.model_service_directory = tmp_path/'service'
        native.inquiry = SimpleNamespace(run_slot=execute)
        result = native.on_reserved_window('commission', lease, engine.check, time.monotonic()+88)
        assert result['identity']['model_digest'] == QWEN.pin
        assert engine.active['retained']
        with pytest.raises(PermissionError):
            engine.mark_submission('a'*64)
    finally:
        engine.finish()
        journal.close()
    assert not driver.held and not driver.model


def test_readonly_status_and_hardlink_refusal(tmp_path):
    from learning.model_service.manager import inspect_status
    path = tmp_path/'unopened'
    assert inspect_status(path)['counts'] == {} and not path.exists()
    path.mkdir(mode=0o700)
    original = tmp_path/'original'
    original.write_bytes(b'untouched')
    os.link(original, path/'model.sqlite3')
    with pytest.raises(PermissionError):
        Manager(path, lambda s:False)
    assert original.read_bytes() == b'untouched'


def test_owner_text_uses_private_commission_and_can_repeat(tmp_path):
    from tools.discovery import main
    from learning.discovery.journal import Journal
    notebook = tmp_path/'research.sqlite3'
    with Journal(notebook):
        pass
    for _ in range(2):
        assert main(['--journal',str(notebook),'model-ask','--fixture','Check units']) == 0
    from learning.model_service.manager import inspect_status
    assert inspect_status(tmp_path/'model-service')['counts'] == {'COMPLETED':2}
