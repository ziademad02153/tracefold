"""Runs inside the prepared environment; records native pytest node IDs and phases."""
import json
import os
from pathlib import Path,PurePosixPath
import shutil
import sys

import pytest


class Evidence:
    def __init__(self):
        self.collected = []
        self.reports = {}
        self.errors = []
        self.skips = []
        self.config = {}

    def pytest_sessionstart(self, session):
        config = session.config
        self.config = {'rootdir':str(config.rootpath), 'config_file':str(config.inipath) if config.inipath else None,
                       'args':list(config.invocation_params.args), 'pytest':pytest.__version__,
                       'plugins':[name for name, plugin in config.pluginmanager.list_name_plugin() if plugin is not None]}

    def pytest_collection_finish(self, session):
        self.collected = [item.nodeid for item in session.items]

    def pytest_collectreport(self, report):
        if report.failed:
            self.errors.append({'id':report.nodeid, 'detail':str(report.longrepr)[:12000]})
        elif report.skipped:
            self.skips.append({'id':report.nodeid,'detail':str(report.longrepr)[:12000]})

    def pytest_runtest_logreport(self, report):
        self.reports.setdefault(report.nodeid, []).append({
            'when':report.when, 'outcome':report.outcome, 'wasxfail':getattr(report,'wasxfail',None),
            'detail':str(report.longrepr)[:12000] if report.longrepr else '', 'seconds':report.duration})

    def result(self, code):
        tests=[]
        for nodeid in self.collected:
            phases = self.reports.get(nodeid, [])
            status, detail = 'not_run', 'No completed test call was recorded.'
            for phase in phases:
                outcome, when = phase['outcome'], phase['when']
                if when != 'call' and outcome == 'failed':
                    status, detail = 'error', phase['detail']
                    break
                if when == 'call' and outcome == 'failed' and phase['detail'].startswith('[XPASS(strict)]'):
                    status, detail = 'xpassed', phase['detail']
                    continue
                if phase['wasxfail']:
                    status = 'xfailed' if outcome == 'skipped' else 'xpassed'
                    detail = phase['detail'] or phase['wasxfail']
                elif outcome == 'skipped':
                    status, detail = 'skipped', phase['detail']
                elif when == 'call':
                    status = 'failed' if outcome == 'failed' else 'passed'
                    detail = phase['detail'] or 'Assertions passed.'
            if status=='passed':  # keep evidence compact for large suites; failures keep full phase detail
                phases=[{'when':p['when'],'outcome':p['outcome'],'seconds':round(p['seconds'],4)} for p in phases]
            tests.append({'id':nodeid,'status':status,'detail':detail,'seconds':round(sum(p['seconds'] for p in phases),4),'native_phases':phases})
        return {'exit_code':int(code),'collected':self.collected,'tests':tests,'collection_errors':self.errors,
                'collection_skips':self.skips,'effective_config':self.config}


if __name__ == '__main__':
    mode, destination = sys.argv[1:3]
    control_dir = Path(os.environ.get('TRACEFOLD_CONTROL', '/control'))
    source_dir = Path(os.environ.get('TRACEFOLD_SOURCE', '/source'))
    temp_dir = Path(os.environ.get('TRACEFOLD_TMP', '/tmp'))
    config=json.loads((control_dir/'config.json').read_text(encoding='utf-8'))
    root=temp_dir/mode/'project'
    if root.exists():
        shutil.rmtree(root, ignore_errors=True)
    root.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source_dir, root)
    component=root/config['component_root']
    build_files=control_dir/'generated.json'
    if build_files.is_file():
        # Files the package build creates (e.g. _version.py); only added when absent from the source copy.
        for item in json.loads(build_files.read_text(encoding='utf-8')):
            path=PurePosixPath(item['path'])
            if path.is_absolute() or any(part in ('','.','..') or '\\' in part or ':' in part for part in path.parts):
                continue
            target=component.joinpath(*path.parts)
            if not target.exists():
                target.parent.mkdir(parents=True,exist_ok=True)
                target.write_text(item['content'],encoding='utf-8')
    generated=mode.endswith('-generated')
    suite_file = control_dir/'suite.json'
    suite=json.loads(suite_file.read_text(encoding='utf-8')) if (generated and suite_file.is_file()) else None
    if suite:
        for file in suite['files']:
            path=PurePosixPath(file['path'])
            if path.is_absolute() or any(part in ('','.','..') or '\\' in part or ':' in part for part in path.parts):
                raise ValueError('Invalid generated file path.')
            target=component.joinpath(*path.parts)
            if target.exists() and target.read_text(encoding='utf-8',errors='replace').rstrip()!=file['content'].rstrip():
                raise ValueError('Generated overlay would overwrite a repository file.')
            target.parent.mkdir(parents=True,exist_ok=True)
            target.write_text(file['content'],encoding='utf-8')
    mutation_file=control_dir/'mutation.json'
    if generated and mutation_file.is_file():
        # Strength measurement: replace one source file in this temporary copy only.
        mutation=json.loads(mutation_file.read_text(encoding='utf-8'))
        path=PurePosixPath(mutation['path'])
        if path.is_absolute() or any(part in ('','.','..') or '\\' in part or ':' in part for part in path.parts):
            raise ValueError('Invalid mutation path.')
        target=component.joinpath(*path.parts)
        if not target.is_file():
            raise ValueError('Mutation target does not exist.')
        target.write_text(mutation['content'],encoding='utf-8')
    os.chdir(component)
    sys.path.insert(0,str(component))
    for relative in reversed(config['pythonpath']):
        sys.path.insert(0,str(component/relative))
    os.environ['PYTEST_DISABLE_PLUGIN_AUTOLOAD']='1'
    import faulthandler
    faulthandler.enable()  # a hard crash (e.g. inside Qt) still reports where it happened
    import importlib.util
    for qt in ('PyQt5','PyQt6','PySide6','PySide2'):
        # Widgets created without an application object abort the whole process; create it up front (offscreen).
        if importlib.util.find_spec(qt) is not None:
            try:
                widgets=__import__(qt+'.QtWidgets',fromlist=['QApplication'])
                _tracefold_qt_app=widgets.QApplication.instance() or widgets.QApplication(['tracefold'])
            except Exception:
                pass
            break
    if mode=='trace-generated':
        # Facts for failure analysis: what each step of the named tests actually did.
        sys.path.insert(0,str(Path(__file__).resolve().parent))
        from step_trace import as_text,trace
        request=json.loads((control_dir/'trace.json').read_text(encoding='utf-8'))
        traces={}
        for item in request['tests'][:20]:
            file=component.joinpath(*PurePosixPath(item['path']).parts)
            module=PurePosixPath(item['path']).with_suffix('').as_posix().replace('/','.')
            try:
                traces[item['path']+'::'+item['test']]=as_text(trace(str(file),module,item['test']))
            except Exception as failure:
                traces[item['path']+'::'+item['test']]='No trace: '+type(failure).__name__+': '+str(failure)[:200]
        Path(destination).write_text(json.dumps(traces))
        sys.exit(0)
    evidence=Evidence()
    args=['-p','no:cacheprovider']
    installed_plugins=control_dir/'plugins.json'
    # Plugins the project declared and installed (recorded at preparation); autoload stays off for anything else.
    declared=json.loads(installed_plugins.read_text(encoding='utf-8')) if installed_plugins.is_file() else []
    for plugin in dict.fromkeys(list(config['plugins'])+declared):
        args += ['-p',plugin]
    selection_file=control_dir/'select.json'
    selected_ids=json.loads(selection_file.read_text(encoding='utf-8')) if generated and selection_file.is_file() else None
    # A selection runs single tests on their own (isolation check); otherwise the whole generated files.
    args += ['-q',*(selected_ids or [file['path'] for file in suite['files']])] if generated else config['pytest_args']
    cov_json = control_dir / f'{mode}-cov.json'
    if mode.startswith('collect'):
        args += ['--collect-only','-q']
    else:
        import importlib.util
        if importlib.util.find_spec('pytest_cov') is not None:  # coverage only when the plugin is installed
            args += ['-p', 'pytest_cov', f'--cov={component}', f'--cov-report=json:{cov_json}']
    code=pytest.main(args,plugins=[evidence])
    result=evidence.result(code)
    if cov_json.is_file():
        try:
            cov_data = json.loads(cov_json.read_text(encoding='utf-8'))
            totals = cov_data.get('totals', {})
            files_cov = {}
            for fpath, finfo in cov_data.get('files', {}).items():
                # coverage.py reports paths relative to the working directory (the component) when it can.
                candidate = Path(fpath)
                if not candidate.is_absolute():
                    rel = candidate.as_posix()
                else:
                    try:
                        rel = candidate.resolve().relative_to(component.resolve()).as_posix()
                    except ValueError:
                        rel = candidate.name
                files_cov[rel] = finfo.get('summary', {})
                if generated:  # line lists feed the strength check; large baselines would exceed the evidence limit
                    files_cov[rel] = {**files_cov[rel], 'lines_executed': finfo.get('executed_lines', [])[:20000],
                                      'lines_missing': finfo.get('missing_lines', [])[:20000]}
            prod_covered = 0
            prod_statements = 0
            for rel, finfo in files_cov.items():
                if not Path(rel).name.startswith('test_'):
                    prod_covered += finfo.get('covered_lines', 0)
                    prod_statements += finfo.get('num_statements', 0)
            prod_pct = round((prod_covered / prod_statements * 100), 2) if prod_statements > 0 else 0.0
            result['coverage'] = {
                'percent_covered': prod_pct if prod_statements > 0 else round(totals.get('percent_covered', 0.0), 2),
                'percent_covered_display': str(int(round(prod_pct))) if prod_statements > 0 else totals.get('percent_covered_display', '0'),
                'covered_lines': prod_covered if prod_statements > 0 else totals.get('covered_lines', 0),
                'num_statements': prod_statements if prod_statements > 0 else totals.get('num_statements', 0),
                'missing_lines': (prod_statements - prod_covered) if prod_statements > 0 else totals.get('missing_lines', 0),
                'files': files_cov
            }
        except Exception:
            pass
    for test in result['tests']:
        test['origin']='generated' if generated else 'existing'
    result['phase']='generated' if generated else 'existing'
    Path(destination).write_text(json.dumps(result))
    try:
        os.chdir(Path.home())
    except Exception:
        pass
    sys.exit(int(code))
