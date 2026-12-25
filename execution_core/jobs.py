"""Durable background jobs for long operations (preparation, generation, review, triage).

The browser starts a job and polls it, so closing or refreshing a page never
cancels work and the result is persisted when the work finishes. Jobs run in a
bounded in-process worker pool; a restart marks unfinished jobs as interrupted
instead of leaving them "running" forever.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import logging
from threading import Lock
from uuid import uuid4

from sqlalchemy import Column, JSON, MetaData, String, Table, select, update

from .contracts import PROGRESS, Cancelled, ProviderError

ACTIVE = ('queued', 'running')
log = logging.getLogger('tracefold.jobs')


def kept(kind):
    """What is left of an operation that did not end. Only a project check stores each file as it is finished."""
    return 'Files that were already finished are kept and will be reused next time.' if kind == 'pipeline' else 'Results saved before this run are unchanged.'


def now():
    return datetime.now(timezone.utc).isoformat()


class JobManager:
    def __init__(self, engine, workers=2, synchronous=False):
        self.engine = engine
        self.synchronous = synchronous  # tests run jobs inline
        self.pool = None if synchronous else ThreadPoolExecutor(max_workers=workers, thread_name_prefix='tracefold-job')
        self.lock = Lock()
        metadata = MetaData()
        self.jobs = Table('execution_jobs', metadata, Column('id', String, primary_key=True), Column('kind', String),
                          Column('subject', String), Column('repo', String), Column('state', String), Column('payload', JSON))
        metadata.create_all(engine)
        with engine.begin() as connection:
            for row in connection.execute(select(self.jobs).where(self.jobs.c.state.in_(ACTIVE))).all():
                connection.execute(update(self.jobs).where(self.jobs.c.id == row.id).values(
                    state='interrupted', payload={**row.payload, 'finished_at': now(),
                                                  'error': 'Tracefold restarted before this job finished. Start it again. ' + kept(row.kind)}))

    def submit(self, kind, subject, repo, work, label):
        """Start work once per (kind, subject); a duplicate request returns the running job."""
        with self.lock:
            with self.engine.begin() as connection:
                existing = connection.execute(select(self.jobs).where(self.jobs.c.kind == kind, self.jobs.c.subject == subject,
                                                                      self.jobs.c.state.in_(ACTIVE))).first()
                if existing:
                    return self._public(existing)
                job_id = uuid4().hex
                payload = {'label': label, 'created_at': now(), 'progress': {'stage': 'queued', 'message': 'Waiting to start…'}}
                connection.execute(self.jobs.insert().values(id=job_id, kind=kind, subject=subject, repo=repo, state='queued', payload=payload))
        if self.synchronous:
            self._run(job_id, work)
        else:
            self.pool.submit(self._run, job_id, work)
        return self.get(job_id)

    def _update(self, job_id, state=None, **fields):
        with self.engine.begin() as connection:
            row = connection.execute(select(self.jobs).where(self.jobs.c.id == job_id)).one()
            values = {'payload': {**row.payload, **fields}}
            if state:
                values['state'] = state
            connection.execute(update(self.jobs).where(self.jobs.c.id == job_id).values(**values))

    def _run(self, job_id, work):
        def reporter(**progress):
            # Progress reports are the cancellation points: long work stops at its next step.
            if self.get(job_id).get('cancel_requested'):
                raise Cancelled()
            self._update(job_id, progress={key: value for key, value in progress.items() if value is not None}, updated_at=now())
        token = PROGRESS.set(reporter)
        self._update(job_id, 'running', started_at=now(), progress={'stage': 'started', 'message': 'Starting…'})
        try:
            result = work()
            self._update(job_id, 'succeeded', finished_at=now(), result=result, progress={'stage': 'done', 'message': 'Finished.'})
        except Cancelled:
            self._update(job_id, 'cancelled', finished_at=now(), error='Stopped at your request. ' + kept(self.get(job_id)['kind']))
        except ProviderError as failure:
            self._update(job_id, 'failed', finished_at=now(), error=str(failure))
        except Exception:  # never leave a job running; details go to the server log only
            log.exception('Job %s failed', job_id)
            self._update(job_id, 'failed', finished_at=now(), error='The operation failed unexpectedly. Saved results are unchanged; check the server log and retry.')
        finally:
            PROGRESS.reset(token)

    def cancel(self, job_id):
        job = self.get(job_id)
        if job['state'] in ACTIVE:
            self._update(job_id, cancel_requested=True, progress={**job.get('progress', {}), 'message': 'Stopping after the current step…'})
        return self.get(job_id)

    def _public(self, row):
        return {'id': row.id, 'kind': row.kind, 'subject': row.subject, 'repo': row.repo, 'state': row.state, **row.payload}

    def get(self, job_id):
        with self.engine.connect() as connection:
            row = connection.execute(select(self.jobs).where(self.jobs.c.id == job_id)).first()
        if row is None:
            raise ProviderError('Job was not found.')
        return self._public(row)

    def list(self, repo, active_only=True):
        query = select(self.jobs).where(self.jobs.c.repo == repo)
        if active_only:
            query = query.where(self.jobs.c.state.in_(ACTIVE))
        with self.engine.connect() as connection:
            rows = connection.execute(query).all()
        return sorted((self._public(row) for row in rows), key=lambda item: item['created_at'])
