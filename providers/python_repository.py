"""First runtime provider: approved pip environments and existing pytest suites."""
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
import tomllib
from uuid import uuid4
from time import monotonic

from packaging.requirements import Requirement, InvalidRequirement
from pydantic import BaseModel, ConfigDict, Field

from execution_core.contracts import ProviderError, identity
from .docker_worker import command, remove, run_args
from . import local_environment

BOOTSTRAP = 'tracefold-pytest:1'


def relative(value, allow_dot=True):
    if value == '.' and allow_dot:
        return value
    if not value or PurePosixPath(value).is_absolute() or any(p in ('','.','..') or '\\' in p or ':' in p or p.endswith((' ','.')) for p in value.split('/')):
        raise ProviderError('Use a repository-relative path without parent traversal.')
    return value


class Config(BaseModel):
    model_config=ConfigDict(extra='forbid', strict=True)
    component_root: str = '.'
    runtime: str = '3.11'
    install_project: bool = True
    requirements_files: list[str] = Field(default_factory=list, max_length=10)
    packages: list[str] = Field(default_factory=lambda:['pytest==8.3.5'], max_length=100)
    extras: list[str] = Field(default_factory=list, max_length=10)
    plugins: list[str] = Field(default_factory=list, max_length=20)
    pytest_args: list[str] = Field(default_factory=lambda:['-q'], max_length=40)
    pythonpath: list[str] = Field(default_factory=list, max_length=10)


def requirement(value):
    if len(value)>500:
        raise ProviderError('Dependency specification is too long.')
    try:
        parsed=Requirement(value)
    except InvalidRequirement as failure:
        raise ProviderError('Unsupported dependency line: '+value) from failure
    if parsed.url:
        raise ProviderError('VCS, local paths and direct dependency URLs need a separate supported profile.')
    return str(parsed)


class PythonRepositoryProvider:
    id='python-pytest'
    version='1'
    capabilities=('repository-snapshot','prepare-environment','collect-existing','run-existing','native-evidence','generate-suites','run-approved-suites',
                  'review-suites','triage-failures','measure-strength','strengthen-suites')

    def __init__(self,environments_dir=None,mode=None):
        self.environments_dir=Path(environments_dir) if environments_dir else local_environment.default_root()
        # auto: Docker sandbox when available, otherwise an isolated host virtualenv.
        self.mode=(mode or os.getenv('TRACEFOLD_EXECUTION_MODE','auto')).lower()
        if self.mode not in ('auto','docker','local'):
            raise ValueError('TRACEFOLD_EXECUTION_MODE must be auto, docker or local.')

    def release_environment(self,environment):
        """Delete the Docker image of an environment that was replaced, so repeated preparation does not fill the disk."""
        image=(environment or {}).get('id','')
        if (environment or {}).get('target')=='docker-linux' and re.fullmatch(r'sha256:[0-9a-f]{64}',image):
            remove('image',image)

    def environment_usable(self,snapshot,config,environment):
        if environment.get('target')!='local-python':
            return True
        try:
            local_environment.check(snapshot,config,environment)
        except ProviderError:
            return False
        return local_environment.usable(Path(environment['venv']))

    def _use_docker(self):
        if self.mode=='local':
            return False
        if self.mode=='docker':
            return True
        return self._docker_available()

    def _local_phase(self,venv,tmp_dir,snapshot,label,policy):
        executor_script=str(Path(__file__).with_name('repository_executor.py').resolve())
        marker=Path(venv)/'tracefold-environment.json'
        generated=json.loads(marker.read_text(encoding='utf-8')).get('build_generated_files',[]) if marker.is_file() else []
        if generated and not (tmp_dir/'generated.json').is_file():
            (tmp_dir/'generated.json').write_text(json.dumps(generated),encoding='utf-8')
        plugins=json.loads(marker.read_text(encoding='utf-8')).get('pytest_plugins',[]) if marker.is_file() else []
        if plugins and not (tmp_dir/'plugins.json').is_file():
            (tmp_dir/'plugins.json').write_text(json.dumps(plugins),encoding='utf-8')
        path=tmp_dir/f'{label}.json'
        env=local_environment.test_environment(venv,{'TRACEFOLD_CONTROL':str(tmp_dir),'TRACEFOLD_SOURCE':str(snapshot.path.resolve()),
                                                     'TRACEFOLD_TMP':str(tmp_dir/'exec')})
        try:
            proc=subprocess.run([str(local_environment.venv_python(venv)),executor_script,label,str(path)],
                                env=env,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=policy.run_seconds,cwd=str(tmp_dir))
        except subprocess.TimeoutExpired:
            return {'collected':[],'tests':[],'collection_errors':[{'detail':f'{label} exceeded the {policy.run_seconds}s execution limit.'}],'exit_code':3}
        if path.is_file():
            result=json.loads(path.read_text(encoding='utf-8'))
        else:
            output='\n'.join([(proc.stdout or '')[-6000:],(proc.stderr or '')[-6000:]]).strip()
            result={'collected':[],'tests':[],'collection_errors':[{'detail':f'The test process ended without results (exit code {proc.returncode}). '
                    +(output or 'It printed nothing; a native crash or a call that exits the process (sys.exit, app.exec) is likely.')}]}
        result['exit_code']=proc.returncode
        return result

    def generation_context(self,snapshot,config,environment):
        from .python_generation import generation_context
        return generation_context(snapshot,config,environment)

    def generate_suite(self,snapshot,config,environment,request,key,policy):
        if environment.get('manifest',{}).get('suite_execution_version',0)<1:
            raise ProviderError('Rebuild the approved environment to enable pinned generated-suite execution.')
        from .python_generation import generate
        return generate(snapshot,config,environment,request,key,policy,
                        trial=lambda files,select=None:self._trial(snapshot,config,environment,files,key,policy,select=select),
                        tracer=lambda files,failing:self._trace(snapshot,config,environment,files,failing,policy))

    def review_suite(self,snapshot,config,environment,suite,rejected,corrections,policy):
        from .python_generation import review
        return review(snapshot,config,environment,suite,rejected,corrections,policy,
                      trial=lambda files,select=None:self._trial(snapshot,config,environment,files,suite['id'],policy,select=select),
                      tracer=lambda files,failing:self._trace(snapshot,config,environment,files,failing,policy))

    def triage(self,snapshot,config,environment,files,failures,policy):
        from .python_generation import catalog
        from .python_quality import source_context_for,triage
        _,modules=catalog(snapshot,config)
        items=[]
        for test in failures:
            path,_,name=test['id'].rpartition('::')
            items.append({'test':name,'path':path.removeprefix(config['component_root'].rstrip('/')+'/') if config['component_root']!='.' else path,'detail':test.get('detail','')})
        known={f['path']:f['content'] for f in files}
        context=[]
        for path in {item['path'] for item in items}:
            code=known.get(path)
            if code is None and (snapshot.path/config['component_root']/path).is_file():
                code=(snapshot.path/config['component_root']/path).read_text(encoding='utf-8',errors='replace')
                files=files+[{'path':path,'content':code}]
            if code:
                context+=source_context_for(modules,code,40000)
        unique={item['path']:item for item in context}
        generated=[f for f in files if any(f['path']==item['path'] for item in items)]
        traces=self._trace(snapshot,config,environment,generated,items,policy) if generated else {}
        return triage(list(unique.values())[:8],files,items,policy.generation_seconds,traces)

    def _trace(self,snapshot,config,environment,files,failing,policy):
        """Step-by-step facts for failing generated tests (isolated host environments only)."""
        if environment.get('target')!='local-python':
            return {}
        try:
            venv=local_environment.check(snapshot,config,environment)
        except ProviderError:
            return {}
        with tempfile.TemporaryDirectory(prefix='tracefold-trace-',ignore_cleanup_errors=True) as temporary:
            tmp_dir=Path(temporary)
            (tmp_dir/'config.json').write_text(json.dumps(config),encoding='utf-8')
            (tmp_dir/'suite.json').write_text(json.dumps({'files':files}),encoding='utf-8')
            (tmp_dir/'trace.json').write_text(json.dumps({'tests':[{'path':f['path'],'test':f['test']} for f in failing]}),encoding='utf-8')
            output=tmp_dir/'trace-result.json'
            marker=Path(venv)/'tracefold-environment.json'
            generated=json.loads(marker.read_text(encoding='utf-8')).get('build_generated_files',[]) if marker.is_file() else []
            if generated:
                (tmp_dir/'generated.json').write_text(json.dumps(generated),encoding='utf-8')
            env=local_environment.test_environment(venv,{'TRACEFOLD_CONTROL':str(tmp_dir),'TRACEFOLD_SOURCE':str(snapshot.path.resolve()),'TRACEFOLD_TMP':str(tmp_dir/'exec')})
            try:
                subprocess.run([str(local_environment.venv_python(venv)),str(Path(__file__).with_name('repository_executor.py').resolve()),'trace-generated',str(output)],
                               env=env,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=min(60,policy.run_seconds),cwd=str(tmp_dir))
            except subprocess.TimeoutExpired:
                return {}
            return json.loads(output.read_text(encoding='utf-8')) if output.is_file() else {}

    def measure_strength(self,snapshot,config,environment,suite,policy):
        """Plant one small bug at a time in executed product lines and count how many the tests catch."""
        from dataclasses import replace
        from execution_core.contracts import report
        from .python_mutation import apply,mutants,plain
        if environment.get('target')!='local-python':
            raise ProviderError('Test strength is measured in the isolated host environment mode in this version.')
        report('strength','Running the tests on your unchanged code…')
        base=self._trial(snapshot,config,environment,suite['files'],suite['id'],policy)
        passing={name for name,result in base['results'].items() if result['status']=='passed'}
        if not passing:
            raise ProviderError('No test passes on the current code, so there is nothing to measure. Review the failures first.')
        files_cov=(base.get('coverage') or {}).get('files',{})
        root=snapshot.path/config['component_root']
        targets=[item['path'] for item in suite['metadata'].get('context',{}).get('selected',[]) if (root/item['path']).is_file()]
        if not targets:
            targets=[path for path in files_cov if not Path(path).name.startswith('test_') and (root/path).is_file()]
        plan=[]
        per_module=max(8,60//max(1,len(targets)))
        unreached=[]
        for path in targets:
            source=(root/path).read_text(encoding='utf-8')
            executed=set(files_cov.get(path,{}).get('lines_executed',[]))
            everywhere=mutants(source,set(range(1,len(source.splitlines())+1)),per_module)
            plan+=[(path,source,m) for m in everywhere if m['line'] in executed]
            # A bug on a line no test runs cannot be caught; counting it keeps the score honest.
            unreached+=[(path,m) for m in everywhere if m['line'] not in executed]
        plan=plan[:60]
        if not plan and not unreached:
            raise ProviderError('No product code was found to mutate. Check that the tests import the project modules.')
        if not plan:
            raise ProviderError('The tests do not run any of the selected product code. Check that the tests import the project modules.')
        quick=replace(policy,run_seconds=min(30,policy.run_seconds))
        survivors,caught=[],0
        for path,mutant in unreached:
            survivors.append({'path':path,'line':mutant['line'],'code':mutant['code'],'change':mutant['what']+' (no test runs this line)',
                              'explanation':plain(mutant,path),'unreached':True})
        for index,(path,source,mutant) in enumerate(plan):
            report('strength',f'Planting test bug {index+1} of {len(plan)} to see if the tests notice…',index,len(plan))
            outcome=self._trial(snapshot,config,environment,suite['files'],suite['id'],quick,
                                mutation={'path':path,'content':apply(source,mutant)})
            detected=bool(outcome['collection_error']) or any(outcome['results'].get(name,{}).get('status')!='passed' for name in passing)
            if detected:
                caught+=1
            else:
                survivors.append({'path':path,'line':mutant['line'],'code':mutant['code'],'change':mutant['what'],'explanation':plain(mutant,path)})
        missing={path:files_cov.get(path,{}).get('lines_missing',[])[:200] for path in targets if files_cov.get(path,{}).get('lines_missing')}
        totals=base.get('coverage') or {}
        total=len(plan)+len(unreached)
        return {'caught':caught,'total':total,'score':round(100*caught/total),'survivors':survivors,'missing_lines':missing,'unreached':len(unreached),
                'line_coverage':totals.get('percent_covered_display'),'modules':targets,'tests_used':sorted(passing)}

    def strengthen_suite(self,snapshot,config,environment,suite,strength,policy,key):
        from .python_generation import strengthen
        return strengthen(snapshot,config,environment,suite,strength,policy,key,
                          trial=lambda files,select=None:self._trial(snapshot,config,environment,files,suite['id'],policy,select=select),
                          tracer=lambda files,failing:self._trace(snapshot,config,environment,files,failing,policy))

    def _trial(self,snapshot,config,environment,files,key,policy,mutation=None,select=None):
        """Run draft files against the source before review. Returns per-test results by name."""
        suite={'id':key,'files':files,'metadata':{'component_root':config['component_root']}}
        if environment.get('target')=='local-python':
            venv=local_environment.check(snapshot,config,environment)
            with tempfile.TemporaryDirectory(prefix='tracefold-trial-',ignore_cleanup_errors=True) as temporary:
                tmp_dir=Path(temporary)
                (tmp_dir/'config.json').write_text(json.dumps(config),encoding='utf-8')
                (tmp_dir/'suite.json').write_text(json.dumps({'files':files}),encoding='utf-8')
                if mutation:
                    (tmp_dir/'mutation.json').write_text(json.dumps(mutation),encoding='utf-8')
                if select:
                    (tmp_dir/'select.json').write_text(json.dumps(select),encoding='utf-8')
                collected=self._local_phase(venv,tmp_dir,snapshot,'collect-generated',policy)
                result=self._local_phase(venv,tmp_dir,snapshot,'run-generated',policy) if collected['exit_code']==0 and collected.get('collected') else collected
        else:
            result=self.execute_suite(snapshot,config,environment,suite,policy)
        tests=[t for t in result.get('tests',[]) if t.get('origin','generated')=='generated']
        problems=[e.get('detail','') for e in result.get('collection_errors',[]) if e.get('detail')]
        return {'results':{t['id'].rpartition('::')[2]:{'status':t['status'],'detail':t.get('detail','')} for t in tests},
                'collection_error':'\n'.join(problems)[-6000:] if problems and not tests else None,
                'coverage':result.get('coverage')}

    def validate_suite(self,snapshot,config,proposal,key):
        from .python_generation import validate_proposal
        return validate_proposal(snapshot,config,proposal,key)

    def validate_suite_target(self,config,suite):
        if config['component_root']!=suite['metadata']['component_root']:
            raise ProviderError('Use the same component root when rerunning this approved suite.')

    def execute_suite(self,snapshot,config,environment,suite,policy):
        if environment.get('target') == 'local-python':
            venv = local_environment.check(snapshot, config, environment)
            self.validate_suite_target(config, suite)
            verified = self.validate_suite(snapshot, config, {'files': suite['files'], 'metadata': suite['metadata']}, suite['id'])
            if verified['files'] != suite['files']:
                raise ProviderError('Approved file identity changed; execution was blocked.')
            with tempfile.TemporaryDirectory(prefix='tracefold-local-', ignore_cleanup_errors=True) as temporary:
                tmp_dir = Path(temporary)
                (tmp_dir / 'config.json').write_text(json.dumps(config), encoding='utf-8')
                (tmp_dir / 'suite.json').write_text(json.dumps({'files': suite['files']}), encoding='utf-8')

                def phase(label):
                    return self._local_phase(venv, tmp_dir, snapshot, label, policy)

                bc = phase('collect-existing')
                baseline_empty = bc['exit_code'] == 5 and not bc.get('collection_errors')
                b = phase('run-existing') if bc['exit_code'] == 0 and bc.get('collected') else bc
                gc = phase('collect-generated')
                g = phase('run-generated') if gc['exit_code'] == 0 and gc.get('collected') else gc
                
                inventory_ok = (baseline_empty or bc.get('collected') == b.get('collected')) and gc.get('collected') == g.get('collected') and bool(g.get('collected'))
                errors = b.get('collection_errors', []) + g.get('collection_errors', [])
                if not inventory_ok: errors += [{'detail': 'Phase inventories are incomplete or differ.'}]
                if not baseline_empty and bc['exit_code'] != 0: errors += [{'detail': 'Existing test collection could not complete.'}]
                if gc['exit_code'] != 0: errors += [{'detail': 'Generated test collection could not complete.'}]
                exit_code = 2 if errors or b['exit_code'] not in (0,1,5) or g['exit_code'] not in (0,1) else 1 if b['exit_code'] == 1 or g['exit_code'] == 1 else 0
                tests = b.get('tests', []) + g.get('tests', [])
                statuses = ['passed','failed','error','skipped','xfailed','xpassed','not_run']
                groups = {label: {'total': sum(t.get('origin') == label for t in tests),
                                  **{status: sum(t.get('origin') == label and t['status'] == status for t in tests) for status in statuses}}
                          for label in ['existing', 'generated']}
                
                result = {
                    'exit_code': exit_code,
                    'collected': b.get('collected', []) + g.get('collected', []),
                    'tests': tests,
                    'collection_errors': errors,
                    'collection_skips': b.get('collection_skips', []) + g.get('collection_skips', []),
                    'groups': groups,
                    'baseline_empty': baseline_empty,
                    'inventory_matches': inventory_ok,
                    'effective_config': {'existing': b.get('effective_config'), 'generated': g.get('effective_config')},
                    'coverage': g.get('coverage') or b.get('coverage'),
                    'execution_mode': 'separate existing and generated phases in an isolated host virtualenv'
                }
                raw = json.dumps(result).encode('utf-8')
                return {
                    **result,
                    'log': 'Executed in isolated environment ' + venv.name + '.',
                    'artifacts': [{'media_type': 'application/json', 'name': 'suite-native-evidence.json',
                                   'sha256': hashlib.sha256(raw).hexdigest(), 'content': raw.decode('utf-8')}]
                }
        if (environment.get('source_hash')!=snapshot.content_hash or environment.get('profile_inputs_hash')!=identity(config)
                or environment.get('manifest',{}).get('suite_execution_version',0)<1):
            raise ProviderError('Prepare a compatible environment for this source/configuration and approved suites.')
        self.validate_suite_target(config,suite)
        verified=self.validate_suite(snapshot,config,{'files':suite['files'],'metadata':suite['metadata']},suite['id'])
        if verified['files']!=suite['files']:
            raise ProviderError('Approved file identity changed; execution was blocked.')
        name='tracefold-suite-'+uuid4().hex
        marker='TRACEFOLD-SUITE-'+uuid4().hex+':'
        with tempfile.TemporaryDirectory(prefix='tracefold-control-') as temporary:
            control=Path(temporary)
            (control/'config.json').write_text(json.dumps(config),encoding='utf-8')
            (control/'suite.json').write_text(json.dumps({'files':suite['files']}),encoding='utf-8')
            wrapper=(
                "import base64,json,pathlib,subprocess,sys\n"
                "python='/opt/tracefold/env/bin/python'\n"
                "def phase(label):\n"
                " path='/tmp/'+label+'.json'\n"
                " code=subprocess.run([python,'/opt/tracefold/executor.py',label,path]).returncode\n"
                " result=json.loads(pathlib.Path(path).read_text()) if pathlib.Path(path).is_file() else {'collected':[],'tests':[],'collection_errors':[{'detail':'No native evidence'}]}\n"
                " result['exit_code']=code\n"
                " return result\n"
                "bc=phase('collect-existing')\n"
                "baseline_empty=bc['exit_code']==5 and not bc.get('collection_errors')\n"
                "b=phase('run-existing') if bc['exit_code']==0 and bc.get('collected') else bc\n"
                "gc=phase('collect-generated')\n"
                "g=phase('run-generated') if gc['exit_code']==0 and gc.get('collected') else gc\n"
                "inventory_ok=(baseline_empty or bc.get('collected')==b.get('collected')) and gc.get('collected')==g.get('collected') and bool(g.get('collected'))\n"
                "errors=b.get('collection_errors',[])+g.get('collection_errors',[])\n"
                "if not inventory_ok: errors += [{'detail':'Phase inventories are incomplete or differ.'}]\n"
                "if not baseline_empty and bc['exit_code']!=0: errors += [{'detail':'Existing test collection could not complete.'}]\n"
                "if gc['exit_code']!=0: errors += [{'detail':'Generated test collection could not complete.'}]\n"
                "exit_code=2 if errors or b['exit_code'] not in (0,1,5) or g['exit_code'] not in (0,1) else 1 if b['exit_code']==1 or g['exit_code']==1 else 0\n"
                "tests=b.get('tests',[])+g.get('tests',[])\n"
                "statuses=['passed','failed','error','skipped','xfailed','xpassed','not_run']\n"
                "groups={label:{'total':sum(t.get('origin')==label for t in tests),**{status:sum(t.get('origin')==label and t['status']==status for t in tests) for status in statuses}} for label in ['existing','generated']}\n"
                "result={'exit_code':exit_code,'collected':b.get('collected',[])+g.get('collected',[]),'tests':tests,'collection_errors':errors,'collection_skips':b.get('collection_skips',[])+g.get('collection_skips',[]),'groups':groups,'baseline_empty':baseline_empty,'inventory_matches':inventory_ok,'effective_config':{'existing':b.get('effective_config'),'generated':g.get('effective_config')},'execution_mode':'separate existing and generated phases in the same pinned environment'}\n"
                "data=json.dumps(result).encode()\n"
                f"print('\\n{marker}'+base64.b64encode(data).decode() if len(data)<{policy.output_bytes//2} else '\\nEvidence exceeds artifact limit.',flush=True)\n")
            args=run_args(name)+['--user','65534:65534','--mount',f'type=bind,source={snapshot.path.resolve()},target=/source,readonly',
                '--mount',f'type=bind,source={control.resolve()},target=/control,readonly',environment['id'],'/opt/tracefold/env/bin/python','-c',wrapper]
            try:
                code,output=command(args,seconds=policy.run_seconds,limit=policy.output_bytes)
                log,separator,artifact=output.rpartition(marker)
                if not separator:
                    raise ProviderError('Combined suite evidence was not returned.\n'+output[-18000:])
                raw=base64.b64decode(artifact.strip(),validate=True)
                result=json.loads(raw)
                return {**result,'log':log[-40000:],'artifacts':[{'media_type':'application/json','name':'suite-native-evidence.json','sha256':hashlib.sha256(raw).hexdigest(),'content':raw.decode()}]}
            finally:
                remove('container',name)

    def discover(self,snapshot,component):
        root=snapshot.path/relative(component)
        if not root.is_dir():
            raise ProviderError('Component root was not found in this snapshot.')
        manifest={}
        if (root/'pyproject.toml').is_file():
            try:
                manifest=tomllib.loads((root/'pyproject.toml').read_text(encoding='utf-8'))
            except (ValueError,UnicodeError) as failure:
                raise ProviderError('pyproject.toml could not be parsed.') from failure
        names=[p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file()]
        requirement_files=sorted(name for name in names if 'requirement' in name.lower() and name.endswith(('.txt','.in')))
        pytest_files=[]
        for name in requirement_files:
            path=root/name
            try:
                if path.stat().st_size<=100000 and any(re.match(r'^\s*pytest(?:[\s\[<>=!~]|$)',line,re.I) for line in path.read_text(encoding='utf-8').splitlines()):
                    pytest_files.append(name)
            except (OSError,UnicodeError):
                pass
        host_py = f"{sys.version_info.major}.{sys.version_info.minor}"
        docker=self._use_docker()
        installable=any((root/name).is_file() for name in ['pyproject.toml','setup.py','setup.cfg'])
        recommended=self._recommend(root,manifest,installable,requirement_files,'3.11' if docker else host_py)
        return {'component_root':component,'runtime_profiles':sorted(list({'3.11', host_py})),'recommended_config':recommended,
                'recommended_runtime':'3.11' if docker else host_py,'execution_mode':'docker' if docker else 'local-venv',
                'project_name':manifest.get('project',{}).get('name'),
                'requires_python':manifest.get('project',{}).get('requires-python'),
                'installable':any((root/name).is_file() for name in ['pyproject.toml','setup.py','setup.cfg']),
                'layout':'src' if (root/'src').is_dir() else 'flat',
                'requirements_files':requirement_files,'pytest_dependency_files':pytest_files,
                'python_files':sum(name.endswith('.py') for name in names),
                'configuration_files':[name for name in ['pytest.ini','.pytest.ini','pyproject.toml','setup.cfg','tox.ini','pytest.toml','.pytest.toml'] if (root/name).is_file()],
                'build_requires':manifest.get('build-system',{}).get('requires',[]),
                'optional_extras':list(manifest.get('project',{}).get('optional-dependencies',{})),
                'test_files':sum(name.endswith('.py') and (name.split('/')[-1].startswith('test_') or name.endswith('_test.py')) for name in names),
                'limits':['Docker sandbox (Linux, Python 3.11) when Docker is available; otherwise an isolated per-project virtualenv on an installed host Python',
                          'Declared requirements and pyproject dependencies are installed into that environment only',
                          'Host virtualenv mode isolates dependencies; it is not a security sandbox']}

    @staticmethod
    def _recommend(root,manifest,installable,requirement_files,runtime):
        """A setup that works for typical projects without asking a non-developer anything."""
        def has_pytest(lines):
            return any(re.match(r'^\s*pytest(?:[\s\[<>=!~;]|$)',str(line),re.I) for line in lines)
        noise=('doc','lint','mypy','typing','format','style','pre-commit','release','publish','bench')
        useful=[name for name in requirement_files if '/' not in name or name.split('/')[0] in ('requirements','reqs')]
        useful=[name for name in useful if not any(word in name.lower() for word in noise)]
        extras_available=manifest.get('project',{}).get('optional-dependencies',{}) or {}
        test_extras=[name for name in extras_available if name.lower() in ('test','tests','testing','dev')][:1]
        if not test_extras:
            # Without a test extra, a project's own tests usually expect its small optional features installed.
            test_extras=[name for name,deps in extras_available.items() if len(deps)<=5
                         and not any(word in name.lower() for word in noise+('all','full','gpu','cuda'))][:6]
        config={'component_root':'.','runtime':runtime,'pythonpath':['src'] if (root/'src').is_dir() else ['.'],'extras':[]}
        if installable and (root/'pyproject.toml').is_file() and manifest.get('project'):
            # Installing brings the dependencies; the source folder still goes first on the import path so tests,
            # coverage and planted-bug measurements use the snapshot's code, not the installed copy.
            config.update({'install_project':True,'extras':test_extras,'requirements_files':[n for n in useful if 'test' in n.lower()][:2],
                           'pythonpath':['src'] if (root/'src').is_dir() else []})
            declared=[item for extra in test_extras for item in extras_available.get(extra,[])]
        else:
            config.update({'install_project':False,'requirements_files':useful[:4]})
            declared=[]
            for name in config['requirements_files']:
                try:
                    declared+=(root/name).read_text(encoding='utf-8').splitlines()
                except (OSError,UnicodeError):
                    pass
        config['packages']=[] if has_pytest(declared) else ['pytest==8.3.5']
        # Test helpers for the kind of project, so behaviour can be exercised without servers, windows or devices.
        sources=''
        for path in list(root.rglob('*.py'))[:400]:
            if not any(part in {'.venv','venv','node_modules','.git'} for part in path.parts):
                try:
                    sources+=path.read_text(encoding='utf-8',errors='ignore')[:20000]
                except OSError:
                    pass
        declared_text=' '.join(str(item) for item in declared).lower()+' '+' '.join(manifest.get('project',{}).get('dependencies',[])).lower()
        helpers={'httpx':('fastapi' in sources or 'starlette' in sources) and 'httpx' not in declared_text,
                 'pytest-qt':any(q in sources for q in ('PyQt5','PyQt6','PySide2','PySide6')) and 'pytest-qt' not in declared_text,
                 'pytest-asyncio':'async def' in sources and 'pytest-asyncio' not in declared_text and 'anyio' not in declared_text}
        config['packages']+=[name for name,needed in helpers.items() if needed]
        return config

    def validate(self,snapshot,config):
        config={key:value for key,value in config.items() if key not in ('resolved_inputs','manifest_hashes')}
        try:
            parsed=Config.model_validate(config)
        except ValueError as failure:
            raise ProviderError('Invalid Python execution configuration: '+str(failure)) from failure
        config=parsed.model_dump()
        for key in ['packages','extras','plugins','pytest_args','pythonpath','requirements_files']:
            config[key]=[value.strip() for value in config[key] if value.strip()]
        host_py = f"{sys.version_info.major}.{sys.version_info.minor}"
        allowed_runtimes = {'3.10', '3.11', '3.12', '3.13', host_py}
        if config['runtime'] not in allowed_runtimes:
            raise ProviderError(f'Configured runtime {config["runtime"]} is not supported. Supported profiles: {", ".join(sorted(allowed_runtimes))}')
        root=snapshot.path/relative(config['component_root'])
        if not root.is_dir():
            raise ProviderError('Component root does not exist.')
        for name in config['requirements_files']+config['pythonpath']:
            relative(name)
        if any(not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.]*', p) for p in config['plugins']):
            raise ProviderError('Use importable pytest plugin names.')
        if any(not re.fullmatch(r'[A-Za-z0-9_-]+', extra) for extra in config['extras']):
            raise ProviderError('Invalid project extra name.')
        forbidden=('--collect-only','--co','--junit','--basetemp','--rootdir','--override-ini','-o','--confcutdir','--noconftest','-p','--pyargs')
        if any(len(arg)>500 or arg.startswith(forbidden) or '\x00' in arg for arg in config['pytest_args']):
            raise ProviderError('These pytest arguments alter collection, plugin or evidence policy. Use the explicit profile fields instead.')
        discovery=self.discover(snapshot,config['component_root'])
        if config['install_project'] and not discovery['installable']:
            raise ProviderError('This component is not installable. Select source-path mode explicitly and declare its import paths.')
        requirements=list(config['packages'])
        inputs={}
        for name in config['requirements_files']:
            path=root/name
            if not path.is_file() or path.stat().st_size>100000:
                raise ProviderError('Requirements file missing or too large: '+name)
            inputs[name]=hashlib.sha256(path.read_bytes()).hexdigest()
            for line in path.read_text(encoding='utf-8').splitlines():
                line=line.split(' #',1)[0].strip()
                if line and not line.startswith('#'):
                    requirements.append(requirement(line))
        manifest={}
        if (root/'pyproject.toml').is_file():
            manifest=tomllib.loads((root/'pyproject.toml').read_text(encoding='utf-8'))
            inputs['pyproject.toml']=hashlib.sha256((root/'pyproject.toml').read_bytes()).hexdigest()
        if config['install_project']:
            requirements += manifest.get('build-system',{}).get('requires',['setuptools','wheel'])
            requirements += manifest.get('project',{}).get('dependencies',[])
            optional=manifest.get('project',{}).get('optional-dependencies',{})
            for extra in config['extras']:
                if extra not in optional:
                    raise ProviderError('Extra is not statically declared in pyproject.toml: '+extra)
                requirements += optional[extra]
        requirements=sorted(set(requirement(value) for value in requirements))
        if not any(Requirement(value).name.lower()=='pytest' for value in requirements):
            raise ProviderError('Declare the intended pytest version in packages or an approved requirements file.')
        for name in config['pythonpath']:
            if not (root/name).is_dir():
                raise ProviderError('Import path does not exist: '+name)
        return {**config,'resolved_inputs':requirements,'manifest_hashes':inputs}

    def _docker_available(self):
        try:
            code, _ = command(['docker', 'info', '--format', '{{.ServerVersion}}'], seconds=10)
            return code == 0
        except Exception:
            return False

    def _base(self):
        try:
            code,output=command(['docker','info','--format','{{.ServerVersion}}'],seconds=25)
        except ProviderError as failure:
            raise ProviderError('Docker Desktop is not answering (it may still be starting). Wait until it shows "Engine running", then retry.') from failure
        if code!=0:
            raise ProviderError('Docker Desktop is not running on your machine. Please open Docker Desktop from the Windows Start menu to enable container testing.')
        code,output=command(['docker','image','inspect','--format','{{.Id}}',BOOTSTRAP],seconds=12)
        if code!=0:
            b_code,b_out=command(['docker','build','-t',BOOTSTRAP,'runner'],seconds=180)
            if b_code!=0:
                raise ProviderError('Could not build the runner image: '+b_out[-1000:])
            code,output=command(['docker','image','inspect','--format','{{.Id}}',BOOTSTRAP],seconds=12)
        return output.strip()

    def prepare(self,snapshot,config,policy):
        if not self._use_docker():
            return local_environment.prepare(snapshot,config,policy,self.environments_dir)
        deadline=monotonic()+policy.prepare_seconds
        def remaining(cap):
            budget=min(cap,deadline-monotonic())
            if budget<=0:
                raise ProviderError('Environment preparation exceeded its approved time limit.')
            return budget
        base=self._base()
        name='tracefold-prepare-'+uuid4().hex
        download='tracefold-download-'+uuid4().hex
        volume='tracefold-wheels-'+uuid4().hex
        log=[]
        code,output=command(['docker','volume','create',volume],seconds=15)
        if code:
            raise ProviderError('Could not create dependency staging volume.')
        try:
            # The networked downloader receives package names only, no repository, credentials or build scripts.
            downloader=("import pathlib,shutil,subprocess,sys\n"
                        "args=[sys.executable,'-m','pip','--isolated','download','--only-binary=:all:',"
                        "'--index-url','https://pypi.org/simple','--disable-pip-version-check','--no-cache-dir','--dest','/tmp/wheels']\n"
                        "result=subprocess.run(args+sys.argv[1:])\n"
                        "if result.returncode: sys.exit(result.returncode)\n"
                        "shutil.copytree('/tmp/wheels','/wheels',dirs_exist_ok=True)\n")
            args=run_args(download,network='bridge')+['--user','0:0','--mount',f'type=volume,source={volume},target=/wheels',base,
                'python','-c',downloader,*config['resolved_inputs']]
            code,output=command(args,seconds=remaining(180),limit=policy.output_bytes)
            log.append(output)
            if code:
                raise ProviderError('Dependency download failed; no source builds or fallback runtime were attempted.\n'+output[-18000:])
            with tempfile.TemporaryDirectory(prefix='tracefold-control-') as temporary:
                control=Path(temporary)
                (control/'config.json').write_text(json.dumps(config),encoding='utf-8')
                (control/'prepare.py').write_bytes(Path(__file__).with_name('container_prepare.py').read_bytes())
                (control/'executor.py').write_bytes(Path(__file__).with_name('repository_executor.py').read_bytes())
                marker='TRACEFOLD-PREPARE-'+uuid4().hex+':'
                args=run_args(name,readonly=False)+['--user','0:0','--mount',f'type=bind,source={snapshot.path.resolve()},target=/source,readonly',
                    '--mount',f'type=bind,source={control.resolve()},target=/control,readonly',
                    '--mount',f'type=volume,source={volume},target=/wheels,readonly',base,'python','/control/prepare.py',marker]
                code,output=command(args,seconds=remaining(policy.prepare_seconds),limit=policy.output_bytes)
                log.append(output)
                if code or marker not in output:
                    raise ProviderError('Offline project installation failed.\n'+output[-18000:])
                metadata=json.loads(output.rsplit(marker,1)[1].strip())
                code,image=command(['docker','commit','--change','USER 65534:65534',name],seconds=remaining(45))
                if code or not re.fullmatch(r'sha256:[0-9a-f]{64}',image.strip()):
                    raise ProviderError('Could not persist the prepared runner image.')
                return {'status':'ready','id':image.strip(),'target':'docker-linux','base_image':base,
                        'source_hash':snapshot.content_hash,'profile_inputs_hash':identity(config),
                        'manifest':metadata,'log':'\n'.join(log)[-30000:],
                        'dependency_mode':'registry wheels; resolved distribution versions and wheel hashes recorded'}
        finally:
            remove('container',download)
            remove('container',name)
            remove('volume',volume)

    def execute(self,snapshot,config,environment,policy):
        if environment.get('target') == 'local-python':
            venv = local_environment.check(snapshot, config, environment)
            with tempfile.TemporaryDirectory(prefix='tracefold-local-', ignore_cleanup_errors=True) as temporary:
                tmp_dir = Path(temporary)
                (tmp_dir / 'config.json').write_text(json.dumps(config), encoding='utf-8')
                result = self._local_phase(venv, tmp_dir, snapshot, 'collect', policy)
                inventory = result.get('collected', [])
                if result['exit_code'] == 0 and inventory:
                    result = self._local_phase(venv, tmp_dir, snapshot, 'run', policy)
                    result['inventory_matches'] = inventory == result.get('collected')
                    if not result['inventory_matches']:
                        result['collection_inventory'] = inventory  # kept only when it differs, as evidence of the mismatch
                        result['collection_errors'] = result.get('collection_errors', []) + [{'detail': 'Collection and execution inventories differ.'}]
                else:
                    result['inventory_matches'] = False
                raw = json.dumps(result).encode('utf-8')
                return {**result, 'log': 'Baseline executed in isolated environment ' + venv.name + '.',
                        'artifacts': [{'media_type': 'application/json', 'name': 'native-test-evidence.json',
                                       'sha256': hashlib.sha256(raw).hexdigest(), 'content': raw.decode('utf-8')}]}
        if environment.get('source_hash')!=snapshot.content_hash or environment.get('profile_inputs_hash')!=identity(config):
            raise ProviderError('Prepared environment does not match this source/configuration.')
        if not environment.get('manifest',{}).get('executor_sha256'):
            raise ProviderError('Rebuild this environment to pin the execution harness before running tests.')
        name='tracefold-repository-'+uuid4().hex
        marker='TRACEFOLD-RESULT-'+uuid4().hex+':'
        with tempfile.TemporaryDirectory(prefix='tracefold-control-') as temporary:
            control=Path(temporary)
            (control/'config.json').write_text(json.dumps(config),encoding='utf-8')
            wrapper=("import base64,json,pathlib,subprocess,sys\n"
                     "python='/opt/tracefold/env/bin/python'\n"
                     "c=subprocess.run([python,'/opt/tracefold/executor.py','collect','/tmp/collect.json'])\n"
                     "result=json.loads(pathlib.Path('/tmp/collect.json').read_text()) if pathlib.Path('/tmp/collect.json').is_file() else {}\n"
                     "inventory=result.get('collected',[])\n"
                     "if c.returncode==0 and inventory:\n"
                     " r=subprocess.run([python,'/opt/tracefold/executor.py','run','/tmp/run.json'])\n"
                     " result=json.loads(pathlib.Path('/tmp/run.json').read_text()) if pathlib.Path('/tmp/run.json').is_file() else {}\n"
                     " result['collection_inventory']=inventory\n"
                     " result['inventory_matches']=inventory==result.get('collected')\n"
                     "else:\n"
                     " result['inventory_matches']=False\n"
                     "data=json.dumps(result).encode()\n"
                     f"print('\\n{marker}'+base64.b64encode(data).decode() if len(data)<{policy.output_bytes//2} else '\\nEvidence exceeds artifact limit.',flush=True)\n")
            args=run_args(name)+['--user','65534:65534','--mount',f'type=bind,source={snapshot.path.resolve()},target=/source,readonly',
                '--mount',f'type=bind,source={control.resolve()},target=/control,readonly',environment['id'],
                '/opt/tracefold/env/bin/python','-c',wrapper]
            try:
                code,output=command(args,seconds=policy.run_seconds,limit=policy.output_bytes)
                log,separator,artifact=output.rpartition(marker)
                if not separator:
                    raise ProviderError('Native test evidence was not returned.\n'+output[-18000:])
                raw=base64.b64decode(artifact.strip(),validate=True)
                result=json.loads(raw)
                if result.get('inventory_matches') is not True:
                    result['collection_errors']=result.get('collection_errors',[])+[{'detail':'Collection and execution inventories differ, or collection did not complete.'}]
                return {**result,'log':log[-40000:],'artifacts':[{'media_type':'application/json','name':'native-test-evidence.json',
                        'sha256':hashlib.sha256(raw).hexdigest(),'content':raw.decode()}]}
            finally:
                remove('container',name)
