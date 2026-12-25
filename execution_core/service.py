"""Own profiles, dispatch and persistence; concrete providers are injected."""
from datetime import datetime, timezone
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict
from datetime import timedelta
from threading import Event, Thread
from time import time
from uuid import uuid4

from sqlalchemy import Column, JSON, MetaData, String, Table, delete, select, update

from .contracts import PROGRESS, SYSTEM_RULES, Policy, ProviderError, identity, reconcile, checked_payload, report

SUITE_BYTES = 40_000_000  # a Thorough draft of a large project holds many test files, each stored with its file's results as well


def now():
    return datetime.now(timezone.utc).isoformat()


class ExecutionService:
    def __init__(self, engine, providers, snapshots, policy=None, export_root=None):
        self.engine, self.providers, self.snapshots = engine, providers, snapshots
        self.export_root = export_root  # where approved tests of GitHub projects are exported to
        self.policy = policy or Policy()
        metadata = MetaData()
        self.profiles = Table("execution_profiles", metadata,
                              Column("id", String, primary_key=True), Column("repo", String),
                              Column("payload", JSON), Column("state", String), Column("token", String))
        self.runs = Table("execution_runs", metadata, Column("id", String, primary_key=True),
                          Column("profile_id", String), Column("payload", JSON))
        self.suites = Table('execution_suites', metadata, Column('id',String,primary_key=True),
                            Column('repo',String), Column('payload',JSON), Column('state',String),Column('token',String))
        # Finished files of a check that is still running, so a stop or a restart does not lose hours of work.
        self.finished = Table('execution_finished_modules', metadata, Column('id', String, primary_key=True), Column('repo', String),
                              Column('created_at', String), Column('payload', JSON))
        metadata.create_all(engine)

    def release_interrupted(self):
        """At startup no operation can still be running in this process; unlock profiles a restart left claimed."""
        with self.engine.begin() as connection:
            for row in connection.execute(select(self.profiles).where(self.profiles.c.state.in_(("preparing", "running", "generating")))).all():
                connection.execute(update(self.profiles).where(self.profiles.c.id == row.id).values(
                    state="ready" if row.payload.get("environment") else "draft", token=uuid4().hex,
                    payload={**row.payload, "error": "The previous operation was interrupted by a restart. Saved results are unchanged; start it again."}))

    def provider(self, key):
        if key not in self.providers:
            raise ProviderError("This provider is not installed. No execution was attempted.")
        return self.providers[key]

    def discover(self, repo, ref, provider_id, component):
        snapshot = self.snapshots(repo, ref)
        if provider_id == 'auto':
            # The first provider that recognises the project wins; the last registered one is the fallback.
            provider_id = next((key for key, item in self.providers.items() if hasattr(item, 'looks_like') and item.looks_like(snapshot, component)),
                               next(iter(self.providers)))
        provider = self.provider(provider_id)
        return {"source": snapshot.public(), "provider_id": provider.id, "provider_version": provider.version,
                "capabilities": list(provider.capabilities), "discovery": provider.discover(snapshot, component)}

    def create(self, repo, ref, provider_id, config, requested_ref=None):
        provider = self.provider(provider_id)
        snapshot = self.snapshots(repo, ref)
        validated = checked_payload(provider.validate(snapshot, config), self.policy.output_bytes)
        profile_id = uuid4().hex
        definition = {"contract_version": 1, "provider_id": provider.id, "provider_version": provider.version,
                      "source": snapshot.public(), "config": validated, "policy": asdict(self.policy)}
        payload = {**definition, "profile_hash": identity(definition), "created_at": now(), "environment": None, "requested_ref": requested_ref or ref}
        with self.engine.begin() as connection:
            connection.execute(self.profiles.insert().values(id=profile_id, repo=repo, payload=payload, state="draft"))
        return self.get(profile_id)

    def get(self, profile_id):
        with self.engine.connect() as connection:
            row = connection.execute(select(self.profiles).where(self.profiles.c.id == profile_id)).first()
            if row is None:
                raise ProviderError("Execution profile was not found.")
            runs = [{"id": r.id, **r.payload} for r in connection.execute(select(self.runs).where(self.runs.c.profile_id == profile_id))]
        runs.sort(key=lambda r: r["started_at"])
        state = row.state
        if state in ("preparing", "running", "generating") and time() - self._alive(row.payload) > self.policy.prepare_seconds + self.policy.run_seconds + self.policy.generation_seconds + 120:
            state = "interrupted"
        return {"id": row.id, "repo": row.repo, "state": state, **row.payload, "runs": runs}

    def list_suites(self, repo):
        with self.engine.connect() as connection:
            rows=connection.execute(select(self.suites).where(self.suites.c.repo==repo)).all()
        return sorted([{'id':row.id,'repo':row.repo,'state':row.state,**row.payload} for row in rows],key=lambda s:s['created_at'])

    def get_suite(self, key):
        with self.engine.connect() as connection:
            row=connection.execute(select(self.suites).where(self.suites.c.id==key)).first()
        if row is None:
            raise ProviderError('Generated suite was not found.')
        return {'id':row.id,'repo':row.repo,'state':row.state,**row.payload}

    def generation_context(self, profile_id):
        profile=self.get(profile_id)
        provider=self._provider_for(profile)
        if 'generate-suites' not in provider.capabilities:
            raise ProviderError('This provider does not support suite generation.')
        source=self.snapshots(profile['repo'],profile['source']['revision'])
        if source.public()!=profile['source']:
            raise ProviderError('Source identity changed.')
        return provider.generation_context(source,profile['config'],profile.get('environment') or {})

    def _suite_definition(self, proposal):
        return {key:proposal[key] for key in ['contract_version','provider_id','provider_version','origin_profile_id','origin_source','request','files','metadata']}

    def generate_suite(self, profile_id, profile_hash, request, reuse=None):
        profile=self.get(profile_id)
        provider=self._provider_for(profile)
        if 'generate-suites' not in provider.capabilities or not profile.get('environment'):
            raise ProviderError('Prepare a supported environment before generating tests.')
        checked_payload(request,20000)
        profile,token=self._claim(profile_id,profile_hash,'generating')
        suite_id=uuid4().hex
        beat=self._heartbeat(profile_id)
        try:
            source=self.snapshots(profile['repo'],profile['source']['revision'])
            if source.public()!=profile['source']:
                raise ProviderError('Source identity changed.')
            # Reuse data is passed alongside the request but never stored in it (it is large and derived).
            asked={**request,'reuse':reuse or {},'checkpoint':lambda item:self._keep(profile['repo'],item)}
            with self._alive_during(profile_id, token):
                proposal=checked_payload(provider.generate_suite(source,profile['config'],profile['environment'],asked,suite_id,self._policy_for(profile)),SUITE_BYTES)
            proposal=checked_payload(provider.validate_suite(source,profile['config'],proposal,suite_id),SUITE_BYTES)
            payload={**proposal,'contract_version':1,'provider_id':profile['provider_id'],'provider_version':profile['provider_version'],
                     'origin_profile_id':profile_id,'origin_source':profile['source'],'origin_environment_id':profile['environment']['id'],
                     'request':request,'created_at':now(),'approved_at':None,'edited':False}
            payload['suite_hash']=identity(self._suite_definition(payload))
            with self.engine.begin() as connection:
                connection.execute(self.suites.insert().values(id=suite_id,repo=profile['repo'],payload=payload,state='draft',token=uuid4().hex))
                held=[self._finished_id(profile['repo'],item) for item in proposal['metadata'].get('module_results') or []]
                connection.execute(delete(self.finished).where(self.finished.c.id.in_(held)))  # the draft holds these now
        finally:
            PROGRESS.reset(beat)
            with self.engine.begin() as connection:
                connection.execute(update(self.profiles).where(self.profiles.c.id==profile_id,self.profiles.c.token==token).values(state='ready'))
        return self.get_suite(suite_id)

    def revise_suite(self, key, suite_hash, files):
        suite=self.get_suite(key)
        if suite['state']!='draft' or suite_hash!=suite['suite_hash']:
            raise ProviderError('Only the exact unapproved draft can be edited. Create a new draft for an approved suite.')
        profile=self.get(suite['origin_profile_id'])
        source=self.snapshots(suite['repo'],suite['origin_source']['revision'])
        checked_payload({'files':files},SUITE_BYTES)
        provider=self._provider_for(profile)
        metadata=provider.edited_metadata(suite,files) if hasattr(provider,'edited_metadata') else suite['metadata']
        proposal=checked_payload(provider.validate_suite(source,profile['config'],{'files':files,'metadata':metadata},key),SUITE_BYTES)
        payload={k:v for k,v in suite.items() if k not in ('id','repo','state')}
        payload.update(proposal)
        payload.update({'edited':True,'edited_at':now()})
        payload['suite_hash']=identity(self._suite_definition(payload))
        with self.engine.begin() as connection:
            row=connection.execute(select(self.suites).where(self.suites.c.id==key)).one()
            if row.state!='draft' or row.payload['suite_hash']!=suite_hash:
                raise ProviderError('Suite changed during editing. Reload it.')
            changed=connection.execute(update(self.suites).where(self.suites.c.id==key,self.suites.c.state=='draft',self.suites.c.token==row.token).values(payload=payload,token=uuid4().hex))
            if changed.rowcount!=1:
                raise ProviderError('Suite was concurrently modified.')
        return self.get_suite(key)

    def review_suite(self, key, suite_hash, rejected, corrections):
        """Apply an engineer's per-test review: drop rejected tests, rewrite corrected expectations."""
        suite=self.get_suite(key)
        if suite['state']!='draft' or suite_hash!=suite['suite_hash']:
            raise ProviderError('Only the exact unapproved draft can be reviewed. Reload it.')
        profile=self.get(suite['origin_profile_id'])
        provider=self._provider_for(profile)
        if 'review-suites' not in provider.capabilities:
            raise ProviderError('This provider does not support behaviour review.')
        checked_payload({'rejected':rejected,'corrections':corrections},50000)
        source=self.snapshots(suite['repo'],suite['origin_source']['revision'])
        proposal=provider.review_suite(source,profile['config'],profile['environment'],suite,rejected,corrections,self._policy_for(profile))
        proposal=checked_payload(provider.validate_suite(source,profile['config'],proposal,key),SUITE_BYTES)
        payload={k:v for k,v in suite.items() if k not in ('id','repo','state')}
        payload.update(proposal)
        payload.update({'edited':True,'edited_at':now()})
        payload['suite_hash']=identity(self._suite_definition(payload))
        with self.engine.begin() as connection:
            row=connection.execute(select(self.suites).where(self.suites.c.id==key)).one()
            if row.state!='draft' or row.payload['suite_hash']!=suite_hash:
                raise ProviderError('Suite changed during review. Reload it.')
            connection.execute(update(self.suites).where(self.suites.c.id==key,self.suites.c.token==row.token).values(payload=payload,token=uuid4().hex))
        return self.get_suite(key)

    def _suite_for_profile(self, profile, suite_id):
        suite=self.get_suite(suite_id)
        if suite['repo']!=profile['repo'] or suite['provider_id']!=profile['provider_id']:
            raise ProviderError('This suite belongs to a different project or provider.')
        return suite

    def measure_strength(self, profile_id, suite_id):
        """Mutation score for a suite on this profile's source. Stored beside the suite; its approved identity is unchanged."""
        profile=self.get(profile_id)
        provider=self._provider_for(profile)
        if 'measure-strength' not in provider.capabilities:
            raise ProviderError('This provider cannot measure test strength.')
        if not profile.get('environment'):
            raise ProviderError('Prepare the environment first.')
        suite=self._suite_for_profile(profile,suite_id)
        profile,token=self._claim(profile_id,profile['profile_hash'],'running')
        beat=self._heartbeat(profile_id)
        try:
            source=self.snapshots(profile['repo'],profile['source']['revision'])
            with self._alive_during(profile_id, token):
                result=checked_payload(provider.measure_strength(source,profile['config'],profile['environment'],suite,self._policy_for(profile)),SUITE_BYTES)
        finally:
            PROGRESS.reset(beat)
            with self.engine.begin() as connection:
                connection.execute(update(self.profiles).where(self.profiles.c.id==profile_id,self.profiles.c.token==token).values(state='ready'))
        result.update({'measured_at':now(),'profile_id':profile_id,'source':profile['source'],'suite_hash':suite['suite_hash']})
        with self.engine.begin() as connection:
            row=connection.execute(select(self.suites).where(self.suites.c.id==suite_id)).one()
            history=(row.payload.get('strength_history') or [])[-9:]+[result]
            connection.execute(update(self.suites).where(self.suites.c.id==suite_id).values(payload={**row.payload,'strength':result,'strength_history':history}))
        return result

    def strengthen_suite(self, profile_id, suite_id):
        """New draft = the existing tests unchanged plus tests aimed at measured gaps. It needs review like any draft."""
        profile=self.get(profile_id)
        provider=self._provider_for(profile)
        if 'strengthen-suites' not in provider.capabilities:
            raise ProviderError('This provider cannot strengthen suites.')
        suite=self._suite_for_profile(profile,suite_id)
        strength=suite.get('strength')
        if not strength or strength.get('suite_hash')!=suite['suite_hash']:
            raise ProviderError('Measure test strength for this exact suite first.')
        profile,token=self._claim(profile_id,profile['profile_hash'],'generating')
        new_id=uuid4().hex
        beat=self._heartbeat(profile_id)
        try:
            source=self.snapshots(profile['repo'],profile['source']['revision'])
            with self._alive_during(profile_id, token):
                proposal=checked_payload(provider.strengthen_suite(source,profile['config'],profile['environment'],suite,strength,self._policy_for(profile),new_id),SUITE_BYTES)
            proposal=checked_payload(provider.validate_suite(source,profile['config'],proposal,new_id),SUITE_BYTES)
            payload={**proposal,'contract_version':1,'provider_id':profile['provider_id'],'provider_version':profile['provider_version'],
                     'origin_profile_id':profile_id,'origin_source':profile['source'],'origin_environment_id':profile['environment']['id'],
                     'request':{'strengthen':suite_id},'created_at':now(),'approved_at':None,'edited':False}
            payload['suite_hash']=identity(self._suite_definition(payload))
            with self.engine.begin() as connection:
                connection.execute(self.suites.insert().values(id=new_id,repo=profile['repo'],payload=payload,state='draft',token=uuid4().hex))
        finally:
            PROGRESS.reset(beat)
            with self.engine.begin() as connection:
                connection.execute(update(self.profiles).where(self.profiles.c.id==profile_id,self.profiles.c.token==token).values(state='ready'))
        return self.get_suite(new_id)

    def triage_run(self, profile_id, run_id):
        """Explain each failure in plain language: likely code defect, wrong expectation, or unclear."""
        profile=self.get(profile_id)
        run=next((item for item in profile['runs'] if item['id']==run_id),None)
        if run is None:
            raise ProviderError('Run was not found for this profile.')
        provider=self._provider_for(profile)
        if 'triage-failures' not in provider.capabilities:
            raise ProviderError('This provider does not support failure analysis.')
        failures=[test for test in run.get('tests',[]) if test.get('status') in ('failed','error')]
        if not failures:
            return {'items':[]}
        suite=self.get_suite(run['suite_id']) if run.get('suite_id') else None
        source=self.snapshots(profile['repo'],profile['source']['revision'])
        result=checked_payload(provider.triage(source,profile['config'],profile['environment'],suite['files'] if suite else [],failures,self._policy_for(profile)),SUITE_BYTES)
        result['analysed_at']=now()
        with self.engine.begin() as connection:
            row=connection.execute(select(self.runs).where(self.runs.c.id==run_id)).one()
            connection.execute(update(self.runs).where(self.runs.c.id==run_id).values(payload={**row.payload,'triage':result}))
        return result

    def approve_suite(self, key, suite_hash):
        suite=self.get_suite(key)
        if suite_hash!=suite['suite_hash'] or identity(self._suite_definition(suite))!=suite_hash:
            raise ProviderError('Suite changed. Review and approve its current identity.')
        with self.engine.begin() as connection:
            row=connection.execute(select(self.suites).where(self.suites.c.id==key)).one()
            if row.payload['suite_hash']!=suite_hash:
                raise ProviderError('Suite changed during approval.')
            changed=connection.execute(update(self.suites).where(self.suites.c.id==key,self.suites.c.token==row.token).values(
                state='approved',payload={**row.payload,'approved_at':now()},token=uuid4().hex))
            if changed.rowcount!=1:
                raise ProviderError('Suite changed during approval. Reload it.')
        return self.get_suite(key)

    def list(self, repo):
        with self.engine.connect() as connection:
            ids = list(connection.scalars(select(self.profiles.c.id).where(self.profiles.c.repo == repo)))
        return sorted((self.get(key) for key in ids), key=lambda item:item['created_at'])

    def activity(self, repo=None):
        with self.engine.connect() as connection:
            profiles = connection.execute(select(self.profiles)).all()
            runs = connection.execute(select(self.runs)).all()
            suite_repos = Counter(connection.scalars(select(self.suites.c.repo)))
        selected = {row.id:row for row in profiles if repo is None or row.repo==repo}
        summaries = {}
        for row in selected.values():
            item=summaries.setdefault(row.repo,{'repo':row.repo,'profile_count':0,'run_count':0,'suite_count':suite_repos[row.repo],'latest_run':None})
            item['profile_count']+=1
        for row in runs:
            if row.profile_id not in selected:
                continue
            item=summaries[selected[row.profile_id].repo]
            run={key:row.payload.get(key) for key in ['status','completed_at','summary']}
            run.update({'id':row.id,'profile_id':row.profile_id})
            item['run_count']+=1
            if item['latest_run'] is None or run['completed_at']>item['latest_run']['completed_at']:
                item['latest_run']=run
        return list(summaries.values())

    def _claim(self, profile_id, profile_hash, state):
        profile = self.get(profile_id)
        if profile_hash != profile["profile_hash"]:
            raise ProviderError("Profile changed. Reload and approve the exact saved configuration.")
        if profile["state"] in ("preparing", "running", "generating"):
            raise ProviderError("An operation is already running for this profile.")
        token = uuid4().hex
        with self.engine.begin() as connection:
            row = connection.execute(select(self.profiles).where(self.profiles.c.id == profile_id)).one()
            if row.state in ("preparing", "running", "generating") and time() - self._alive(row.payload) <= self.policy.prepare_seconds + self.policy.run_seconds + self.policy.generation_seconds + 120:
                raise ProviderError("An operation is already running for this profile.")
            changed = connection.execute(update(self.profiles).where(self.profiles.c.id == profile_id,
                self.profiles.c.state == row.state, self.profiles.c.token == row.token).values(
                    state=state, token=token, payload={**row.payload, "started_epoch": time(), "approved_at": now()}))
            if changed.rowcount != 1:
                raise ProviderError("Another operation claimed this profile. Reload it.")
        return profile, token

    @staticmethod
    def _alive(payload):
        return max(payload.get("started_epoch", 0), payload.get("heartbeat_epoch", 0))

    def _heartbeat(self, profile_id):
        """Forward progress to the job and record that the profile operation is still alive."""
        outer = PROGRESS.get()
        def reporter(**fields):
            with self.engine.begin() as connection:
                row = connection.execute(select(self.profiles).where(self.profiles.c.id == profile_id)).first()
                if row is not None:
                    connection.execute(update(self.profiles).where(self.profiles.c.id == profile_id, self.profiles.c.token == row.token)
                                       .values(payload={**row.payload, "heartbeat_epoch": time()}))
            if outer is not None:
                outer(**fields)
        return PROGRESS.set(reporter)

    @contextmanager
    def _alive_during(self, profile_id, token):
        """Record every minute that the operation is still running. One silent step (many test files, hundreds of planted
        mistakes) may last longer than the time after which an operation without a sign of life counts as interrupted."""
        done = Event()

        def beat():
            while not done.wait(60):
                with self.engine.begin() as connection:
                    row = connection.execute(select(self.profiles).where(self.profiles.c.id == profile_id, self.profiles.c.token == token)).first()
                    if row is None:
                        return
                    connection.execute(update(self.profiles).where(self.profiles.c.id == profile_id, self.profiles.c.token == token)
                                       .values(payload={**row.payload, "heartbeat_epoch": time()}))
        thread = Thread(target=beat, name='tracefold-alive', daemon=True)
        thread.start()
        try:
            yield
        finally:
            done.set()
            thread.join()

    def _provider_for(self, profile):
        provider = self.provider(profile["provider_id"])
        if provider.version != profile["provider_version"]:
            raise ProviderError("Provider version changed. Create and approve a new profile.")
        SYSTEM_RULES.set(tuple(self.rules_for(profile["repo"])) if profile.get("repo") else ())
        return provider

    def rules_for(self, repo):
        """Accepted system-file rules of a project; the application connects its store here."""
        return ()

    def _policy_for(self, profile):
        return Policy(**profile.get('policy', asdict(self.policy)))

    def prepare(self, profile_id, profile_hash):
        if 'prepare-environment' not in self._provider_for(self.get(profile_id)).capabilities:
            raise ProviderError('This provider does not support environment preparation.')
        profile, token = self._claim(profile_id, profile_hash, "preparing")
        try:
            provider = self._provider_for(profile)
            source = self.snapshots(profile["repo"], profile["source"]["revision"])
            if source.public() != profile["source"]:
                raise ProviderError("Saved source identity changed; environment preparation was blocked.")
            environment = checked_payload(provider.prepare(source, profile["config"], self._policy_for(profile)), self.policy.output_bytes)
            if environment.get("status") != "ready" or not environment.get("id"):
                raise ProviderError("Provider did not return a ready environment identity.")
            error = None
        except Exception as failure:
            environment, error = None, str(failure) if isinstance(failure, ProviderError) else "Environment preparation failed. Check the runner and retry."
        with self.engine.begin() as connection:
            row = connection.execute(select(self.profiles).where(self.profiles.c.id == profile_id)).one()
            connection.execute(update(self.profiles).where(self.profiles.c.id == profile_id, self.profiles.c.token == token).values(
                state="ready" if environment else "blocked", payload={**row.payload, "environment": environment, "error": error}))
        previous = row.payload.get("environment")
        if previous and previous.get("id") != (environment or {}).get("id") and not self._environment_in_use(previous.get("id"), profile_id):
            try:
                getattr(self._provider_for(profile), "release_environment", lambda _: None)(previous)
            except Exception:
                pass  # cleanup must never fail a preparation
        return self.get(profile_id)

    def _environment_in_use(self, environment_id, except_profile):
        """Identical inputs can give two profiles the same environment (one image ID); it is released only when unused."""
        with self.engine.connect() as connection:
            rows = connection.execute(select(self.profiles.c.id, self.profiles.c.payload).where(self.profiles.c.id != except_profile)).all()
        return any((row.payload.get("environment") or {}).get("id") == environment_id for row in rows)

    def run(self, profile_id, profile_hash, suite_id=None, suite_hash=None):
        if bool(suite_id)!=bool(suite_hash):
            raise ProviderError('Provide both the approved suite ID and hash, or neither for an existing-tests run.')
        existing = self.get(profile_id)
        provider=self._provider_for(existing)
        if not {'collect-existing','run-existing'}.issubset(provider.capabilities):
            raise ProviderError('This provider does not support collecting and running existing tests.')
        if not existing.get("environment"):
            raise ProviderError("Prepare the approved environment before running existing tests.")
        suite=None
        if suite_id:
            suite=self.get_suite(suite_id)
            if (suite['state']!='approved' or suite_hash!=suite['suite_hash'] or suite['repo']!=existing['repo']
                    or suite['provider_id']!=existing['provider_id'] or suite['provider_version']!=existing['provider_version']
                    or identity(self._suite_definition(suite))!=suite_hash):
                raise ProviderError('Run only the exact approved suite against a compatible project/provider.')
            if 'run-approved-suites' not in provider.capabilities:
                raise ProviderError('This provider cannot execute approved suites.')
            provider.validate_suite_target(existing['config'],suite)
        profile, token = self._claim(profile_id, profile_hash, "running")
        started = now()
        try:
            source = self.snapshots(profile["repo"], profile["source"]["revision"])
            if source.public() != profile["source"]:
                raise ProviderError("Source identity changed. Execution was blocked.")
            policy = self._policy_for(profile)
            with self._alive_during(profile_id, token):
                native=(provider.execute_suite(source,profile['config'],profile['environment'],suite,policy) if suite
                        else provider.execute(source,profile['config'],profile['environment'],policy))
            result = reconcile(native, policy)
        except Exception as failure:
            result = {"status": "blocked", "error": str(failure) if isinstance(failure, ProviderError) else "Execution could not complete. Check the runner.",
                      "collected": [], "tests": [], "exit_code": None}
        payload = {**result, "source": profile["source"], "profile_hash": profile_hash,
                   "environment_id": profile["environment"]["id"], "provider_id": profile["provider_id"],
                   "environment_snapshot": profile["environment"],
                   "provider_version": profile["provider_version"], "started_at": started, "completed_at": now()}
        if suite:
            payload.update({'suite_id':suite_id,'suite_hash':suite['suite_hash'],'suite_origin_source':suite['origin_source']})
            with self.engine.connect() as connection:
                previous=[{'id':row.id,**row.payload} for row in connection.execute(select(self.runs))
                          if row.payload.get('suite_id')==suite_id and row.payload.get('suite_hash')==suite['suite_hash']]
            if previous:
                before=max(previous,key=lambda item:item['completed_at'])
                old={t['id']:t['status'] for t in before['tests'] if t.get('origin')=='generated'}
                new={t['id']:t['status'] for t in payload['tests'] if t.get('origin')=='generated'}
                payload['comparison']={'previous_run_id':before['id'],'previous_source':before['source'],
                    'same_suite':True,'same_environment':before['environment_id']==payload['environment_id'],
                    'complete':before['status']!='blocked' and payload['status']!='blocked',
                    'source_changed':before['source']!=payload['source'],'added':sorted(set(new)-set(old)),
                    'removed':sorted(set(old)-set(new)),'changes':[{'id':key,'before':old[key],'after':new[key]} for key in sorted(set(old)&set(new)) if old[key]!=new[key]]}
                old_base={t['id'] for t in before['tests'] if t.get('origin')=='existing'}
                new_base={t['id'] for t in payload['tests'] if t.get('origin')=='existing'}
                payload['comparison']['existing_inventory']={'added':sorted(new_base-old_base),'removed':sorted(old_base-new_base)}
        with self.engine.begin() as connection:
            connection.execute(self.runs.insert().values(id=uuid4().hex, profile_id=profile_id, payload=payload))
            connection.execute(update(self.profiles).where(self.profiles.c.id == profile_id, self.profiles.c.token == token).values(state="ready"))
        return self.get(profile_id)

    @staticmethod
    def _finished_id(repo, item):
        return f"{repo}|{item['module']}|{item['sha']}"

    def _keep(self, repo, item):
        with self.engine.begin() as connection:
            key, old = self._finished_id(repo, item), (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
            connection.execute(delete(self.finished).where((self.finished.c.id == key) | (self.finished.c.created_at < old)))
            connection.execute(self.finished.insert().values(id=key, repo=repo, created_at=now(), payload=item))

    def forget(self, repo):
        """Drop the finished files of an unfinished check when the project itself is deleted."""
        with self.engine.begin() as connection:
            connection.execute(delete(self.finished).where(self.finished.c.repo == repo))

    def _reusable(self, repo, depth='quick'):
        """Per-module results of an interrupted check, earlier drafts and approved sets, newest first, keyed by module and source
        hash. A Quick result never stands in for a Thorough one."""
        with self.engine.connect() as connection:
            found = [row.payload for row in connection.execute(select(self.finished).where(self.finished.c.repo == repo)).all()]
        for suite in sorted(self.list_suites(repo), key=lambda s: s.get('created_at', ''), reverse=True):
            metadata = suite.get('metadata', {})
            found += [{'depth': metadata.get('depth', 'thorough'), **item} for item in metadata.get('module_results', []) or []]
        reuse = {}
        for item in found:
            if depth != 'thorough' or item.get('depth', 'thorough') == 'thorough':
                reuse.setdefault(item['module'] + '@' + item['sha'], item)
        return reuse

    def auto_pipeline(self, profile_id, profile_hash, depth='thorough'):
        profile = self.get(profile_id)
        if profile.get("environment") and hasattr(self._provider_for(profile), "environment_usable"):
            source = self.snapshots(profile["repo"], profile["source"]["revision"])
            if not self._provider_for(profile).environment_usable(source, profile["config"], profile["environment"]):
                report("prepare", "The project environment was damaged or removed; rebuilding it…")
                profile = self.prepare(profile_id, profile_hash)
                profile_hash = profile["profile_hash"]
        if not profile.get("environment"):
            report("prepare", "Installing the project's dependencies into an isolated environment…")
            profile = self.prepare(profile_id, profile_hash)
            if not profile.get("environment"):
                raise ProviderError(profile.get("error") or "Environment preparation failed.")
            profile_hash = profile["profile_hash"]
        provider = self._provider_for(profile)
        if "generate-suites" not in provider.capabilities:
            return self.run(profile_id, profile_hash)
        source = self.snapshots(profile["repo"], profile["source"]["revision"])
        context_data = provider.generation_context(source, profile["config"], profile["environment"])
        targets = context_data.get("targets", [])
        if not targets:
            return self.run(profile_id, profile_hash)
        selection = [t["id"] for t in targets]
        report("generate", f"Generating tests for {len(selection)} modules…", 0, len(selection))
        default_dir = context_data.get("options", {}).get("default_test_directory", ".")
        intent = "Auto-generate comprehensive unit and integration tests covering core classes, functions, and state transitions."
        suite = self.generate_suite(profile_id, profile_hash, {
            "selection": selection,
            "intent": intent,
            "depth": depth if depth in ("quick", "thorough") else "thorough",
            "options": {"test_directory": default_dir}
        }, reuse=self._reusable(profile["repo"], depth))
        # Generated assertions are a draft until an engineer reviews and approves
        # their exact hash. The pipeline never approves its own output.
        return {**self.get(profile_id), "draft_suite_id": suite["id"]}

    def unlock_profile(self, profile_id):
        """Release a profile that an interrupted operation left marked busy. The caller checks that no job of this
        project is still active; the new token makes any late write from the interrupted operation a no-op."""
        with self.engine.begin() as connection:
            row = connection.execute(select(self.profiles).where(self.profiles.c.id == profile_id)).first()
            if row is None:
                raise ProviderError("Execution profile was not found.")
            if row.state not in ("preparing", "running", "generating"):
                return self.get(profile_id)
            connection.execute(update(self.profiles).where(self.profiles.c.id == profile_id, self.profiles.c.token == row.token).values(
                state="ready" if row.payload.get("environment") else "draft", token=uuid4().hex,
                payload={**row.payload, "error": "The previous operation was stopped. Saved results are unchanged; start it again."}))
        return self.get(profile_id)

    # ------------------------------------------------------------ export of approved tests

    def _approved_for_export(self, suite_id):
        suite = self.get_suite(suite_id)
        if suite["state"] != "approved":
            raise ProviderError("Only approved tests can be exported. Review and approve this test set first.")
        if not suite.get("files"):
            raise ProviderError("This test set contains no test files to export.")
        root = suite.get("metadata", {}).get("component_root", ".") or "."
        files = []
        for f in suite["files"]:
            path = f"{root}/{f['path']}" if root != "." else f["path"]
            parts = path.split("/")
            if (not path or path.startswith("/") or any(p in ("", ".", "..") or "\\" in p or ":" in p for p in parts)):
                raise ProviderError(f"Test file path {f['path']!r} is not a plain project-relative path; nothing was exported.")
            files.append((path, f["content"]))
        return suite, files

    def _last_result(self, suite):
        with self.engine.connect() as connection:
            rows = connection.execute(select(self.runs)).all()
        runs = sorted((r.payload for r in rows if r.payload.get("suite_id") == suite["id"]), key=lambda p: p.get("completed_at") or "")
        return runs[-1].get("summary") if runs else None

    def export_suite_local(self, suite_id: str, target_dir: str | None = None):
        """Write approved tests into the project folder (local projects) or a Tracefold export folder (GitHub projects).
        A file that already exists with different content is never overwritten: the export stops before writing."""
        from pathlib import Path
        suite, files = self._approved_for_export(suite_id)
        if target_dir and target_dir.strip():
            target = Path(target_dir.strip())
            if not target.is_absolute():
                raise ProviderError("Choose a full folder path to export to.")
        else:
            resolver = getattr(self.snapshots, "local_resolver", None)
            local = resolver(suite["repo"]) if resolver else None
            if local and Path(local).is_dir():
                target = Path(local)
            elif self.export_root:
                target = Path(self.export_root).joinpath(*suite["repo"].split("/"))
            else:
                raise ProviderError("No export folder is configured. Choose a folder to export to.")
        target = target.resolve()
        planned, conflicts, unchanged = [], [], []
        for path, content in files:
            destination = target.joinpath(*path.split("/")).resolve()
            if not destination.is_relative_to(target):
                raise ProviderError(f"{path} would be written outside the export folder; nothing was exported.")
            if destination.exists():
                try:
                    same = destination.is_file() and destination.read_text(encoding="utf-8") == content
                except (OSError, UnicodeDecodeError):
                    same = False
                (unchanged if same else conflicts).append(path)
                continue
            planned.append((destination, content))
        if conflicts:
            raise ProviderError("These files already exist with different content, so nothing was exported: " + ", ".join(conflicts[:10])
                                + ". Move or rename them first, or export to another folder.")
        written = []
        try:
            for destination, content in planned:
                destination.parent.mkdir(parents=True, exist_ok=True)
                with open(destination, "x", encoding="utf-8", newline="\n") as handle:  # "x": never replace a file
                    handle.write(content)
                written.append(str(destination))
        except OSError as failure:
            raise ProviderError(f"Export stopped after {len(written)} file(s): {failure.strerror or failure}.") from failure
        message = f"Exported {len(written)} test file(s) to {target}." + (f" {len(unchanged)} file(s) were already there unchanged." if unchanged else "")
        return {"success": True, "target_dir": str(target), "files": written, "unchanged": unchanged, "message": message}

    @staticmethod
    def _github_call(method, url, token, body=None, seconds=20):
        """One GitHub API call; failures become plain messages (status and GitHub's own reason)."""
        import json
        from urllib.error import HTTPError, URLError
        from urllib.request import Request, urlopen
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": "Tracefold-Export",
                   "X-GitHub-Api-Version": "2022-11-28"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        try:
            with urlopen(Request(url, data=data, headers=headers, method=method), timeout=seconds) as response:  # noqa: S310 (fixed https host)
                raw, code = response.read(5_000_000), response.status
            return code, json.loads(raw) if raw else {}
        except HTTPError as failure:
            try:
                reason = json.loads(failure.read(200_000) or b"{}").get("message", "")
            except ValueError:
                reason = ""
            return failure.code, {"message": reason}
        except (URLError, TimeoutError, OSError) as failure:
            raise ProviderError("GitHub could not be reached. Check the network connection and retry.") from failure

    def export_suite_github(self, suite_id: str, token: str | None = None, branch_name: str | None = None):
        """Open a pull request that adds the approved tests at their own paths on a new branch."""
        import base64
        import os
        import re
        from urllib.parse import quote
        suite, files = self._approved_for_export(suite_id)
        repo = suite["repo"]
        if repo.startswith("local/") or not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repo):
            raise ProviderError("This project is a folder on this computer, not a GitHub repository. Export it to the folder instead.")
        gh_token = (token or "").strip() or os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
        if not gh_token:
            raise ProviderError("A GitHub token is required to create a branch and pull request. Provide a personal access token or export to a folder.")
        branch = (branch_name or "").strip() or f"tracefold/tests-{suite_id[:8]}"
        if not re.fullmatch(r"[A-Za-z0-9._/-]{1,120}", branch) or ".." in branch or branch.startswith(("/", "-")) or branch.endswith((".lock", "/")):
            raise ProviderError("Use a branch name made of letters, digits, dots, dashes, underscores and slashes.")
        api = f"https://api.github.com/repos/{repo}"
        status, info = self._github_call("GET", api, gh_token)
        if status != 200:
            raise ProviderError(f"GitHub refused access to {repo} ({status}{': ' + info['message'] if info.get('message') else ''}). Check the token's repository permission.")
        base = info.get("default_branch") or "main"
        status, ref = self._github_call("GET", f"{api}/git/ref/heads/{quote(base, safe='/')}", gh_token)
        if status != 200:
            raise ProviderError(f"Could not read the {base} branch ({status}).")
        status, created = self._github_call("POST", f"{api}/git/refs", gh_token, {"ref": f"refs/heads/{branch}", "sha": ref["object"]["sha"]})
        if status not in (200, 201, 422):  # 422: the branch exists from an earlier export
            raise ProviderError(f"Could not create branch {branch} ({status}{': ' + created['message'] if created.get('message') else ''}).")
        for path, content in files:
            url = f"{api}/contents/{quote(path, safe='/')}"
            status, existing = self._github_call("GET", f"{url}?ref={quote(branch, safe='')}", gh_token)
            payload = {"message": f"test: add {path} (approved in Tracefold)", "content": base64.b64encode(content.encode()).decode(), "branch": branch}
            if status == 200:
                if isinstance(existing, dict) and existing.get("sha") and base64.b64decode(existing.get("content", "") or "") == content.encode():
                    continue
                if not str(branch).startswith("tracefold/") or not isinstance(existing, dict):
                    raise ProviderError(f"{path} already exists on branch {branch}; nothing more was changed. Use a new branch name.")
                payload["sha"] = existing.get("sha")
            status, answer = self._github_call("PUT", url, gh_token, payload)
            if status not in (200, 201):
                raise ProviderError(f"Could not add {path} ({status}{': ' + answer['message'] if answer.get('message') else ''}).")
        summary = self._last_result(suite)
        count = sum(len(re.findall(r"^\s*(?:def test_|TEST(?:_F)?\s*\(|void\s+test_)", content, re.M)) for _, content in files)
        result_line = (f"Last run in Tracefold: {summary.get('passed', 0)} passed, {summary.get('failed', 0)} failed, "
                       f"{summary.get('error', 0)} errors out of {summary.get('total', 0)}." if summary else "These tests have not been run in Tracefold yet.")
        body = ("Tests generated with Tracefold and reviewed and approved by a person before export.\n\n"
                f"- Test files: {len(files)} ({count} tests)\n- {result_line}\n\n"
                + "\n".join(f"- `{path}`" for path, _ in files[:50])
                + "\n\nRun them in your usual pipeline before merging.")
        status, pr = self._github_call("POST", f"{api}/pulls", gh_token, {"title": f"test: add {count} approved tests", "body": body, "head": branch, "base": base})
        if status == 422:
            owner = repo.split("/")[0]
            status, existing = self._github_call("GET", f"{api}/pulls?state=open&head={quote(owner + ':' + branch, safe='')}", gh_token)
            if status != 200 or not existing:
                raise ProviderError(f"GitHub did not open the pull request ({pr.get('message') or 'no changes to propose'}).")
            pr = existing[0]
        elif status not in (200, 201):
            raise ProviderError(f"Could not open the pull request ({status}{': ' + pr['message'] if pr.get('message') else ''}).")
        return {"success": True, "pr_url": pr.get("html_url"), "pr_number": pr.get("number"), "branch": branch,
                "message": f"Pull request #{pr.get('number')} is open on GitHub."}
