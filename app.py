import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from pathlib import Path
from time import time

from ai_review import review_diff
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import JSON, Column, MetaData, String, Table, create_engine, select, update, func
from sqlalchemy.exc import IntegrityError

REPOSITORIES = {
    "tracefold-demo/retry-service": {
        "name": "tracefold-demo/retry-service",
        "description": "Python service with retry policy checks",
    },
}
PULL_REQUESTS = {
    "tracefold-demo/retry-service": [{
        "number": 14,
        "title": "Update retry limit",
        "base": "2b110be17c6400d8c46c52396a1c99b8e1381150",
        "head": "823a2c86efa2b76c87c3d12d1d674adbbfc61d8a",
        "diff": "--- a/retry.py\n+++ b/retry.py\n@@ -1,2 +1,2 @@\n def retry_limit(requested):\n-    return min(requested, 3)\n+    return max(requested, 3)",
        "checks": [
            {"version": "Baseline", "status": "Passed", "log": "test_caps_retries: expected 3, got 3"},
            {"version": "Proposed change", "status": "Failed", "log": "test_caps_retries: expected 3, got 5"},
        ],
    }],
}

root = Path(__file__).resolve().parent
from runtime_paths import runtime_directory, snapshot_directory
data_root = runtime_directory(root, os.getenv('TRACEFOLD_DATA_DIR'))
data_root.mkdir(parents=True, exist_ok=True)
import hashlib
LOCAL_PROJECTS_FILE = data_root / "local_projects.json"
LOCAL_PROJECTS = {}
if LOCAL_PROJECTS_FILE.is_file():
    try:
        LOCAL_PROJECTS = json.loads(LOCAL_PROJECTS_FILE.read_text(encoding="utf-8"))
        for k, p in LOCAL_PROJECTS.items():
            if Path(p).is_dir():
                REPOSITORIES[k] = {
                    "name": k,
                    "description": f"Local workspace ({p})",
                    "local_path": str(p),
                }
    except Exception:
        LOCAL_PROJECTS = {}

def save_local_projects():
    try:
        LOCAL_PROJECTS_FILE.write_text(json.dumps(LOCAL_PROJECTS, indent=2), encoding="utf-8")
    except Exception:
        pass
engine = create_engine(os.getenv("DATABASE_URL") or f"sqlite:///{data_root / 'tracefold.db'}")
metadata = MetaData()
projects = Table("projects", metadata, Column("repo", String, primary_key=True))
reports = Table(
    "reports", metadata,
    Column("id", String, primary_key=True),
    Column("repo", String, nullable=False),
    Column("snapshot", JSON, nullable=False),
)
reviews = Table(
    "ai_reviews", metadata,
    Column("report_id", String, primary_key=True),
    Column("state", JSON, nullable=False),
    Column("token", String, nullable=False),
)
metadata.create_all(engine)

app = FastAPI(title="Tracefold")
from project_management import WorkspaceWriteGate
workspace_writes = WorkspaceWriteGate()


LOCAL_HOSTS = {'localhost', '127.0.0.1', '::1', *filter(None, (h.strip().lower() for h in os.getenv('TRACEFOLD_ALLOWED_HOSTS', '').split(',')))}


def _host_name(value):
    """The host part of a Host header or an origin, without port or brackets."""
    value = (value or '').strip().lower()
    value = re.sub(r'^[a-z][a-z0-9+.-]*://', '', value).split('/', 1)[0]
    if value.startswith('['):
        return value[1:value.find(']')] if ']' in value else ''
    return value.rsplit(':', 1)[0] if value.count(':') == 1 else value


def foreign_request(request):
    """Tracefold runs on this computer and has no sign-in. A web page on another site must not be able to use it from
    the browser: requests naming another host (DNS rebinding) and changes sent from another site's page are refused."""
    if _host_name(request.headers.get('host')) not in LOCAL_HOSTS:
        return 'This address is not allowed. Open Tracefold at http://127.0.0.1 or http://localhost.'
    if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
        origin = request.headers.get('origin')
        if origin is not None and _host_name(origin) not in LOCAL_HOSTS:
            return 'Changes can only be made from Tracefold itself.'
        if origin is None and request.headers.get('sec-fetch-site') == 'cross-site':
            return 'Changes can only be made from Tracefold itself.'
    return None


@app.middleware('http')
async def protect_workspace_deletion(request, call_next):
    problem = foreign_request(request)
    if problem:
        return JSONResponse(status_code=403, content={'detail': problem})
    if request.url.path.startswith('/api/') and request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
        try:
            with workspace_writes.enter(exclusive=request.method == 'DELETE'):
                return await call_next(request)
        except HTTPException as error:
            return JSONResponse(status_code=error.status_code, content={'detail': error.detail})
    response = await call_next(request)
    if not request.url.path.startswith(('/api/', '/assets/')):
        # The page shell must be revalidated so users get a new build after an update;
        # hashed /assets files stay cacheable.
        response.headers['Cache-Control'] = 'no-cache'
    return response


class ConnectRepository(BaseModel):
    repo: str


class CreateReport(ConnectRepository):
    number: int


def connected(repo):
    with engine.connect() as connection:
        if connection.scalar(select(projects.c.repo).where(projects.c.repo == repo)) is None:
            raise HTTPException(404, "Connect this repository first.")


def github(path, accept="application/vnd.github+json"):
    request = Request("https://api.github.com/repos/" + path, headers={
        "Accept": accept, "User-Agent": "Tracefold",
    })
    try:
        with urlopen(request, timeout=12) as response:
            payload = response.read(4_000_001)
    except HTTPError as error:
        if error.code == 404:
            raise HTTPException(404, "GitHub resource not found. Private repositories require a GitHub App.")
        if error.code in (403, 429):
            raise HTTPException(503, "GitHub denied or rate-limited this request. Try again later.")
        raise HTTPException(502, "GitHub could not return this resource.")
    except (URLError, TimeoutError):
        raise HTTPException(502, "Could not reach GitHub.")
    if len(payload) > 4_000_000:
        raise HTTPException(413, "This GitHub response exceeds the preview size limit.")
    return json.loads(payload) if accept.endswith("+json") else payload.decode("utf-8", errors="replace")


def repository_name(value):
    raw = value.strip().strip("'\"")
    if not raw:
        raise HTTPException(422, "Please provide a folder path or GitHub repository.")

    candidate = Path(raw)
    if candidate.is_dir():
        folder = candidate.resolve()
        folder_name = folder.name or "project"
        slug = re.sub(r"[^A-Za-z0-9_.-]", "-", folder_name).strip("-") or "project"
        repo_key = f"local/{slug}"
        if repo_key in LOCAL_PROJECTS and LOCAL_PROJECTS[repo_key] != str(folder):
            repo_key = f"local/{slug}-{hashlib.sha256(str(folder).encode()).hexdigest()[:6]}"
        LOCAL_PROJECTS[repo_key] = str(folder)
        save_local_projects()
        REPOSITORIES[repo_key] = {
            "name": repo_key,
            "description": f"Local workspace ({folder})",
            "local_path": str(folder),
        }
        return repo_key

    if raw in LOCAL_PROJECTS:
        return raw

    if raw.startswith("local/"):
        if re.fullmatch(r"local/[A-Za-z0-9_.-]+", raw):
            return raw
        raise HTTPException(422, "Invalid local repository identifier.")

    is_url = raw.startswith("http://") or raw.startswith("https://")
    if not is_url:
        if "\\" in raw or raw.startswith("./") or raw.startswith("../") or re.match(r"^[a-zA-Z]:", raw):
            raise HTTPException(422, f"Local directory does not exist: {raw}")

    gh_val = raw.removeprefix("https://github.com/").removeprefix("http://github.com/").rstrip("/").removesuffix(".git")
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", gh_val) or gh_val.split("/")[1] in (".", ".."):
        raise HTTPException(422, "Enter a valid local folder path or GitHub repository URL.")
    return gh_val


def pull_summary(pull):
    return {"number": pull["number"], "title": pull["title"],
            "base": pull["base"]["sha"], "head": pull["head"]["sha"]}


@app.get("/api/repositories")
def repositories():
    return list(REPOSITORIES.values())


@app.get("/api/projects")
def list_projects():
    with engine.connect() as connection:
        return [REPOSITORIES.get(repo, {"name": repo, "description": "Public GitHub repository"})
                for repo in connection.scalars(select(projects.c.repo))]


@app.post("/api/projects/demo")
def connect_demo_project():
    """Adds the bundled demo project (a small oven controller with one deliberate bug)."""
    return connect_repository(ConnectRepository(repo=str(root / "examples" / "demo-oven")))


@app.post("/api/projects")
def connect_repository(request: ConnectRepository):
    repo = repository_name(request.repo)
    with engine.connect() as connection:
        existing = connection.scalar(select(projects.c.repo).where(func.lower(projects.c.repo) == repo.lower()))
    if existing:
        return REPOSITORIES.get(existing, {'name': existing, 'description': 'Public GitHub repository'})
    if repo not in REPOSITORIES:
        repo = github(repo)["full_name"]
    try:
        with engine.begin() as connection:
            connection.execute(projects.insert().values(repo=repo))
    except IntegrityError:
        connected(repo)
    return REPOSITORIES.get(repo, {"name": repo, "description": "Public GitHub repository"})


@app.get("/api/pulls")
def list_pulls(repo: str):
    connected(repo)
    if repo.startswith("local/"):
        return []
    if repo not in PULL_REQUESTS:
        return [pull_summary(pull) for pull in github(repo + "/pulls?state=all&sort=updated&per_page=30")]
    return [{key: pull[key] for key in ("number", "title", "base", "head")}
            for pull in PULL_REQUESTS[repo]]


@app.get("/api/reports")
def list_reports(repo: str):
    connected(repo)
    with engine.connect() as connection:
        return [
            {"id": row.id, "number": row.snapshot["number"], "title": row.snapshot["title"], "head": row.snapshot["head"]}
            for row in connection.execute(select(reports).where(reports.c.repo == repo))
        ]


@app.post("/api/reports", status_code=201)
def create_report(request: CreateReport):
    connected(request.repo)
    report_id = uuid4().hex
    if request.number < 1:
        raise HTTPException(422, "Enter a positive pull request number.")
    if request.repo in PULL_REQUESTS:
        pull = next((item for item in PULL_REQUESTS[request.repo] if item["number"] == request.number), None)
        if pull is None:
            raise HTTPException(404, "Pull request was not found.")
        snapshot = {**pull, "source": "GitHub demo fixture"}
    else:
        path = f"{request.repo}/pulls/{request.number}"
        summary = pull_summary(github(path))
        # Resolve the PR merge base, then request a diff between immutable revisions.
        comparison = github(f"{request.repo}/compare/{summary['base']}...{summary['head']}")
        diff_base = comparison["merge_base_commit"]["sha"]
        diff = github(
            f"{request.repo}/compare/{diff_base}...{summary['head']}",
            "application/vnd.github.diff",
        )
        snapshot = {
            **summary, "target_base": summary["base"], "base": diff_base,
            "diff": diff, "checks": [], "source": "GitHub public repository",
        }
    with engine.begin() as connection:
        connection.execute(reports.insert().values(id=report_id, repo=request.repo, snapshot=snapshot))
    return {"id": report_id, "repo": request.repo, **snapshot}


@app.get("/api/reports/{report_id}")
def get_report(report_id: str):
    with engine.connect() as connection:
        row = connection.execute(select(reports).where(reports.c.id == report_id)).first()
    if row is None:
        raise HTTPException(404, "Review report was not found.")
    with engine.connect() as connection:
        review = connection.scalar(select(reviews.c.state).where(reviews.c.report_id == report_id))
    if review and review["status"] == "running" and time() - review["started"] > 210:
        review = {**review, "status": "failed", "error": "Review was interrupted. Retry the review."}
    return {"id": row.id, "repo": row.repo, **row.snapshot, "ai_review": review}


@app.post("/api/reports/{report_id}/ai")
def review_report(report_id: str):
    report = get_report(report_id)
    if not report["diff"].strip() or len(report["diff"]) > 28000:
        raise HTTPException(422, "Choose a nonempty change under 28,000 characters for AI review.")
    started = time()
    running = {"status": "running", "started": started}
    with engine.begin() as connection:
        try:
            # A savepoint keeps PostgreSQL usable when a report was already reviewed.
            with connection.begin_nested():
                connection.execute(reviews.insert().values(report_id=report_id, state={"status": "new"}, token="initial"))
        except IntegrityError:
            pass
        row = connection.execute(select(reviews).where(reviews.c.report_id == report_id)).one()
        previous = row.state
        token = uuid4().hex
        if previous.get("result"):
            running["result"] = previous["result"]
        if previous["status"] == "running" and started - previous["started"] <= 210:
            raise HTTPException(409, "A review is already running for this report.")
        changed = connection.execute(
            update(reviews).where(reviews.c.report_id == report_id, reviews.c.token == row.token)
            .values(state=running, token=token)
        )
        if changed.rowcount != 1:
            raise HTTPException(409, "A review is already starting. Refresh the report.")
    try:
        result = review_diff(report["diff"])
        state = {"status": "completed", "started": started, "result": result}
    except ValueError as error:
        state = {"status": "failed", "started": started, "error": str(error)}
        if previous.get("result"):
            state["result"] = previous["result"]
    except Exception:
        state = {"status": "failed", "started": started, "error": "Review could not complete. Retry the review."}
        if previous.get("result"):
            state["result"] = previous["result"]
    with engine.begin() as connection:
        connection.execute(update(reviews).where(
            reviews.c.report_id == report_id, reviews.c.token == token
        ).values(state=state))
    return get_report(report_id)


from workbench import create_router
import model_settings

model_settings.configure(data_root)
app.include_router(create_router(engine, github, connected))


class ModelSelection(BaseModel):
    test_model: str | None = None
    review_model: str | None = None
    triage_model: str | None = None


@app.get("/api/settings/models")
def read_model_settings():
    try:
        models, error = model_settings.available(), None
    except (OSError, ValueError) as failure:
        models, error = [], "The company model server is unreachable: " + str(failure)[:200]
    return {"server": model_settings.base_url(), "reachable": error is None, "error": error, "available": models,
            "selected": {role: model_settings.model(role) for role in model_settings.DEFAULTS},
            "defaults": model_settings.DEFAULTS}


@app.put("/api/settings/models")
def update_model_settings(request: ModelSelection):
    values = request.model_dump(exclude_none=True)
    try:
        names = {item["name"] for item in model_settings.available()}
    except (OSError, ValueError):
        raise HTTPException(503, "The company model server is unreachable; the selection was not changed.")
    unknown = [value for value in values.values() if value not in names]
    if unknown:
        raise HTTPException(422, "Not installed on the model server: " + ", ".join(unknown))
    return {"selected": model_settings.save(values)}

# Composition root: the core/API never import a concrete runtime provider.
from execution_core.service import ExecutionService
from execution_api import create_execution_router
from snapshot_store import GithubSnapshots
from providers.python_repository import PythonRepositoryProvider
from providers.cpp_repository import CHostProvider

execution_service = ExecutionService(engine, {'c-host': CHostProvider(),
                                              'python-pytest': PythonRepositoryProvider(environments_dir=os.getenv('TRACEFOLD_ENVIRONMENTS_DIR') or data_root / 'environments')},
    GithubSnapshots(snapshot_directory(root, data_root), github, connected, local_resolver=lambda r: LOCAL_PROJECTS.get(r)),
    export_root=data_root / 'exported')
from execution_core.jobs import JobManager

job_manager = JobManager(engine, workers=int(os.getenv('TRACEFOLD_JOB_WORKERS', '2')))
execution_service.release_interrupted()  # jobs run in this process, so anything still claimed is from before a restart
app.include_router(create_execution_router(execution_service, connected, job_manager))
from project_management import create_project_management_router

from board_api import create_board_router
from requirements_store import RequirementStore, create_requirements_router

requirement_store = RequirementStore(engine)
execution_service.rules_for = requirement_store.accepted
app.include_router(create_board_router(connected, lambda r: LOCAL_PROJECTS.get(r)))
app.include_router(create_requirements_router(requirement_store, connected, execution_service))


def delete_local_project(repo):
    requirement_store.remove_project(repo)  # every deleted project, local or GitHub
    if repo in LOCAL_PROJECTS:
        LOCAL_PROJECTS.pop(repo, None)
        REPOSITORIES.pop(repo, None)
        save_local_projects()

app.include_router(create_project_management_router(engine, on_delete=delete_local_project))


if (root / "dist").is_dir():
    app.mount("/", StaticFiles(directory=root / "dist", html=True), name="frontend")
