"""HTTP adapter for generic execution services. Providers are injected."""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from execution_core.contracts import ProviderError


class Discover(BaseModel):
    repo: str
    ref: str | None = Field(default=None, max_length=200)
    provider_id: str = 'python-pytest'
    component: str = '.'


class CreateProfile(BaseModel):
    repo: str
    ref: str | None = Field(default=None, max_length=200)
    provider_id: str = 'python-pytest'
    config: dict
    requested_ref: str|None = Field(default=None,max_length=200)


class ApproveProfile(BaseModel):
    profile_hash: str


class PipelineRequest(ApproveProfile):
    depth: str = Field(default='thorough', pattern='^(quick|thorough)$')


class RunProfile(ApproveProfile):
    suite_id: str|None = None
    suite_hash: str|None = None


class GenerateSuite(ApproveProfile):
    request: dict


class RevisionProfile(ApproveProfile):
    ref: str = Field(min_length=1,max_length=200)


class SuiteApproval(BaseModel):
    suite_hash: str


class SuiteRevision(SuiteApproval):
    files: list[dict]


class SuiteReview(SuiteApproval):
    rejected: list[str] = Field(default_factory=list, max_length=500)
    corrections: dict[str, str] = Field(default_factory=dict)


class ExportLocal(BaseModel):
    target_dir: str | None = None


class ExportGithub(BaseModel):
    token: str | None = None
    branch_name: str | None = None


def create_execution_router(service, connected, jobs=None):
    router=APIRouter(prefix='/api/executions')
    if jobs is None:
        from execution_core.jobs import JobManager
        jobs=JobManager(service.engine, synchronous=True)

    def perform(work):
        try:
            return work()
        except ProviderError as failure:
            raise HTTPException(422,str(failure)) from failure

    def profile(key):
        item=perform(lambda:service.get(key))
        connected(item['repo'])
        return item

    def suite(key):
        item=perform(lambda:service.get_suite(key))
        connected(item['repo'])
        return item

    @router.get('/suites')
    def suites(repo:str):
        connected(repo)
        return service.list_suites(repo)

    @router.get('/suites/{key}')
    def read_suite(key:str):
        return suite(key)

    @router.post('/suites/{key}/export-local')
    def export_local(key:str, request:ExportLocal = None):
        suite(key)
        target = request.target_dir if request else None
        return perform(lambda:service.export_suite_local(key, target))

    @router.post('/suites/{key}/export-github')
    def export_github(key:str, request:ExportGithub = None):
        suite(key)
        token = request.token if request else None
        branch = request.branch_name if request else None
        return perform(lambda:service.export_suite_github(key, token, branch))

    @router.post('/suites/{key}/approve')
    def approve_suite(key:str,request:SuiteApproval):
        suite(key)
        return perform(lambda:service.approve_suite(key,request.suite_hash))

    @router.post('/suites/{key}/revise')
    def revise_suite(key:str,request:SuiteRevision):
        suite(key)
        return perform(lambda:service.revise_suite(key,request.suite_hash,request.files))

    @router.get('/profiles/{key}/generation-context')
    def generation_context(key:str):
        profile(key)
        return perform(lambda:service.generation_context(key))

    @router.post('/profiles/{key}/revision',status_code=201)
    def revision_profile(key:str,request:RevisionProfile):
        item=profile(key)
        if request.profile_hash!=item['profile_hash']:
            raise HTTPException(422,'The reviewed profile changed. Reload before selecting a revision.')
        return perform(lambda:service.create(item['repo'],request.ref,item['provider_id'],item['config']))

    @router.post('/profiles/{key}/suites',status_code=202)
    def generate_suite(key:str,request:GenerateSuite):
        item=profile(key)
        return jobs.submit('generate',key,item['repo'],lambda:service.generate_suite(key,request.profile_hash,request.request),'Generating tests')

    @router.post('/suites/{key}/review',status_code=202)
    def review_suite(key:str,request:SuiteReview):
        item=suite(key)
        return jobs.submit('review',key,item['repo'],lambda:service.review_suite(key,request.suite_hash,request.rejected,request.corrections),'Saving your decisions')

    @router.post('/profiles/{key}/runs/{run_id}/triage',status_code=202)
    def triage_run(key:str,run_id:str):
        item=profile(key)
        return jobs.submit('triage',run_id,item['repo'],lambda:service.triage_run(key,run_id),'Explaining the problems')

    @router.post('/profiles/{key}/suites/{suite_id}/strength',status_code=202)
    def measure_strength(key:str,suite_id:str):
        item=profile(key)
        return jobs.submit('strength',suite_id,item['repo'],lambda:service.measure_strength(key,suite_id),'Measuring test strength')

    @router.post('/profiles/{key}/suites/{suite_id}/strengthen',status_code=202)
    def strengthen_suite(key:str,suite_id:str):
        item=profile(key)
        return jobs.submit('strengthen',suite_id,item['repo'],lambda:service.strengthen_suite(key,suite_id),'Writing tests for the gaps')

    @router.get('/jobs')
    def list_jobs(repo:str,active:bool=True):
        connected(repo)
        return jobs.list(repo,active)

    @router.post('/jobs/{key}/cancel')
    def cancel_job(key:str):
        item=perform(lambda:jobs.get(key))
        connected(item['repo'])
        return jobs.cancel(key)

    @router.get('/jobs/{key}')
    def read_job(key:str):
        item=perform(lambda:jobs.get(key))
        connected(item['repo'])
        return item

    @router.get('/providers')
    def providers():
        return [{'id':p.id,'version':p.version,'capabilities':list(p.capabilities)} for p in service.providers.values()]

    @router.get('/activity')
    def activity(repo:str|None=None):
        if repo is not None:
            connected(repo)
        return service.activity(repo)

    @router.post('/discover')
    def discover(request:Discover):
        connected(request.repo)
        ref = request.ref or ("local" if request.repo.startswith("local/") else "main")
        return perform(lambda:service.discover(request.repo,ref,request.provider_id,request.component))

    @router.post('/profiles',status_code=201)
    def create(request:CreateProfile):
        connected(request.repo)
        ref = request.ref or ("local" if request.repo.startswith("local/") else "main")
        requested_ref = request.requested_ref or ref
        return perform(lambda:service.create(request.repo,ref,request.provider_id,request.config,requested_ref=requested_ref))

    @router.get('/profiles')
    def list_profiles(repo:str):
        connected(repo)
        return service.list(repo)

    @router.get('/profiles/{key}')
    def read_profile(key:str):
        return profile(key)

    @router.post('/profiles/{key}/prepare')
    def prepare(key:str,request:ApproveProfile):
        profile(key)
        return perform(lambda:service.prepare(key,request.profile_hash))

    @router.post('/profiles/{key}/runs')
    def run(key:str,request:RunProfile):
        profile(key)
        return perform(lambda:service.run(key,request.profile_hash,request.suite_id,request.suite_hash))

    @router.post('/profiles/{key}/auto-pipeline',status_code=202)
    def auto_pipeline(key:str,request:PipelineRequest):
        item=profile(key)
        return jobs.submit('pipeline',key,item['repo'],lambda:service.auto_pipeline(key,request.profile_hash,request.depth),'Generating tests')

    @router.post('/profiles/{key}/unlock')
    def unlock(key:str):
        item=profile(key)
        if any(job.get('subject') in (key,*[s['id'] for s in service.list_suites(item['repo']) if s.get('origin_profile_id')==key]) for job in jobs.list(item['repo'])):
            raise HTTPException(409,'An operation for this project is still running. Stop it first, or wait for it to finish.')
        return perform(lambda:service.unlock_profile(key))

    return router
