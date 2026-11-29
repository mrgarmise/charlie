"""Host adapters. Workers receive their own proposal in the Factory evidence envelope."""
from .contracts import FixtureProvider, ModelRequest, Scope
from .manager import Manager

TASKS = dict(inventor='refinement', archivist='summary', scientist='critique', researcher='summary',
             implementer='comparison', review='critique', brief='synthesis', **{'prior-art-review':'comparison', 'meditation-broad':'refinement',
                                             'meditation-scoped':'refinement'})


class ResearchAssistance:
    def __init__(self, directory, factory, *, fixture=False):
        self.factory = factory
        self.notebook = directory.parent / "research.sqlite3"
        self.manager = Manager(directory, self.active, FixtureProvider() if fixture else None)

    def scope(self, mission, name, attempt):
        with self.factory.connect() as db:
            row = db.execute('SELECT lease FROM sandbox_assignment WHERE mission=? AND name=? AND attempts=?',
                             (mission, name, attempt)).fetchone()
        if not row or not row[0] or not self.factory.lease_is_active(mission, name, attempt):
            raise PermissionError('no active Factory lease')
        view = self.factory.inspect(mission)
        node = next(node for node in view['nodes'] if node['name'] == name)
        sources = tuple(view['tasks'][dep]['evidence']['digest'] for dep in node['depends_on'])
        return Scope(mission, f'{name}:{attempt}', name, node['capability'], 'specialist', row[0], sources)

    def active(self, scope):
        if scope.origin == 'owner':
            return owner_active(self.notebook, scope)
        try:
            name, attempt = scope.commission.rsplit(':', 1)
            return self.scope(scope.session, name, int(attempt)) == scope
        except (ValueError, KeyError, PermissionError, StopIteration):
            return False

    def assist(self, mission, name, attempt, goal, inputs):
        scope = self.scope(mission, name, attempt)
        if scope.role not in TASKS:
            return None
        client = self.manager.client(scope)
        # The Factory supplies exactly the dependency envelopes authorized for this role.
        body = goal[:160]
        for dependency in inputs.values():
            rows = dependency['payload']['result'].get('sources', ())
            if rows and isinstance(rows[0], dict) and isinstance(rows[0].get('excerpt'), str):
                body += ' Quoted source: ' + rows[0]['excerpt'][:80]
                break
        references = scope.sources[:3]
        job = client.submit(ModelRequest('role-assistance', TASKS[scope.role], body, references))
        self.manager.dispatch()
        row = client.result(job)
        model = row['result'] or {}
        return dict(request=job, state=row['state'], model=model.get('model'), output_sha=model.get('output_sha'))

def owner_scope(journal, question):
    row = journal.db.execute("SELECT at FROM events WHERE kind='owner-model-request' AND subject=?", (question,)).fetchone()
    if not row:
        raise PermissionError('owner commission required')
    requested = float(row[0])
    return Scope(f'owner-day-{int(requested // 86400)}', question, 'owner', 'owner', 'owner', requested + 90, (question,))


def owner_active(path, scope):
    from learning.discovery.journal import Journal
    try:
        with Journal(path, read_only=True) as journal:
            return owner_scope(journal, scope.commission) == scope
    except (PermissionError, FileNotFoundError):
        return False
