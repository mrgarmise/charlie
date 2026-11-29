"""Borrow exactly one catalogued Discovery consultation from an existing root window."""
import time
from .contracts import ModelRequest, ModelResult, QWEN, Scope, digest
from .manager import Manager


class ReservedQwen:
    capabilities = QWEN

    def __init__(self, lease, question, prompt_sha, commission, consult):
        self.lease, self.slot = lease, lease.id
        self.question, self.prompt_sha, self.commission = question, prompt_sha, commission
        self.consult = consult

    def admit(self, job):
        self.lease.inspect()
        return (job['task'] == 'discovery-catalog' and job['input_sha'] == self.prompt_sha
                and job['session'] == self.slot and job['principal'] == 'discovery'
                and job['sources'] == [self.question] and 40 <= self.lease.ends_at-time.time() <= 90)

    def execute(self, job, check):
        # consult is the existing NativeInquiry closure. It rechecks the root catalog,
        # prepares this lease, invokes OperationalProvider, journals, and checks unload.
        raw = self.consult(job['prompt'], check)
        pin = raw['identity']['model_digest']
        if pin != QWEN.pin:
            raise ValueError('unexpected native result identity')
        return ModelResult(raw['answer'], pin, 'completed-unload-confirmed', raw.get('retained_event_id', self.slot), raw.get('metrics', {}))


def reserved_consult(directory, commission, lease, catalog, text, guard, consult):
    sha = digest(text)
    question = catalog.get(sha)
    if question is None:
        raise PermissionError('NOT_RUN: no exact catalog grant')
    scope = Scope(lease.id, commission, 'discovery', 'inquiry', 'executive', lease.ends_at, (question,))
    def admitted(candidate):
        guard()
        return candidate == scope
    manager = Manager(directory, admitted)
    client = manager.client(scope)
    job = client.submit(ModelRequest('one-question', 'discovery-catalog', text, (question,)))
    if client.status(job) != "QUEUED":
        raise PermissionError("slot has a durable prior disposition")
    adapter = ReservedQwen(lease, question, sha, commission, consult)
    manager.dispatch(reserved=adapter, exact_id=job)
    row = client.result(job)
    if row['state'] != 'COMPLETED':
        raise InterruptedError('catalog dispatch incomplete: ' + row['state'])
    result = row['result']
    return dict(answer=result['answer'], identity={'model_digest': result['pin']},
                metrics=result['metrics'], model_service_request=job)
