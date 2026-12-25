"""Bounded repository-context generation. Source inspection never imports project code."""
import ast
import hashlib
import json
import keyword
from pathlib import Path
from time import monotonic

from pydantic import BaseModel,ConfigDict,Field

from execution_core.contracts import ProviderError
import model_settings


class Case(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    name:str=Field(pattern=r'^test_[A-Za-z0-9_]+$',max_length=150)
    description:str=Field(min_length=1,max_length=500)


class Plan(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    title:str=Field(min_length=1,max_length=200)
    scenarios:list[Case]=Field(min_length=1)
    test_code:str=Field(min_length=20,max_length=150000)


def catalog(snapshot,config):
    root=snapshot.path/config['component_root']
    modules={}
    for path in sorted(root.rglob('*.py')):
        relative=path.relative_to(root).as_posix()
        if any(part in {'.venv','venv','node_modules','tests','test','__pycache__'} for part in Path(relative).parts) or path.name.startswith('test_') or path.name in {'setup.py','conftest.py'}:
            continue
        if path.stat().st_size>200000:
            continue
        parts=relative.removesuffix('.py').split('/')
        if parts[0]=='src':
            parts=parts[1:]
        if parts[-1]=='__init__':
            parts=parts[:-1]
        if not parts or any(not p.isidentifier() or keyword.iskeyword(p) for p in parts):
            continue
        try:
            source=path.read_text(encoding='utf-8-sig')
            tree=ast.parse(source)
        except (UnicodeError,SyntaxError):
            continue
        symbols=[node.name for node in tree.body if isinstance(node,(ast.FunctionDef,ast.ClassDef)) and not node.name.startswith('_')]
        if not symbols:
            symbols=[target.id for node in tree.body if isinstance(node, ast.Assign) for target in node.targets if isinstance(target, ast.Name) and not target.id.startswith('_')][:8]
        modules['.'.join(parts)]={'id':relative,'module':'.'.join(parts),'symbols':symbols,'source':source,'tree':tree}
    return root,modules


def generation_context(snapshot,config,environment):
    root,modules=catalog(snapshot,config)
    directories={'.'}
    for file in root.rglob('test_*.py'):
        directory=file.parent.relative_to(root).as_posix()
        if len(directory)<200:
            directories.add(directory)
    if (root/'tests').is_dir():
        directories.add('tests')
    return {'targets':[{'id':m['id'],'label':m['module'],'description':', '.join(m['symbols'][:12])} for m in modules.values() if m['symbols']],
            'max_selection':10,'options':{'test_directories':sorted(directories),'default_test_directory':'tests' if (root/'tests').is_dir() else '.'},
            'environment_ready':bool(environment.get('manifest',{}).get('suite_execution_version',0)>=1),
            'limits':['Select up to ten modules per batch; full bounded module context is retained.',
                      'Generation infers or verifies expected behavior and human review; it does not certify the selected modules.',
                      'Generated execution uses the project configuration and explicit generated file; baseline selection arguments apply to existing tests.']}


def context_for(snapshot,config,request):
    from .python_repository import relative
    root,modules=catalog(snapshot,config)
    selection=request.get('selection')
    intent=request.get('intent')
    if not isinstance(intent, str) or not intent.strip():
        intent = "Verify expected functional behavior, edge cases, state transitions and boundary exceptions for all public symbols."
        request['intent'] = intent
    elif len(intent.strip()) > 5000:
        raise ProviderError('Expected behavior must be under 5000 characters.')
    if (not isinstance(selection,list) or not 1<=len(selection)<=50 or not all(isinstance(key,str) for key in selection) or len(set(selection))!=len(selection)):
        raise ProviderError('Choose between one and fifty modules to generate tests.')
    indexed={module['id']:module for module in modules.values() if module['symbols']}
    if any(key not in indexed for key in selection):
        raise ProviderError('A selected source module is unavailable or outside the generation limits.')
    options=request.get('options',{})
    if not isinstance(options,dict) or set(options)-{'test_directory'}:
        raise ProviderError('Unsupported generation options.')
    directory=relative(options.get('test_directory','tests' if (root/'tests').is_dir() else '.'))
    if not (root/directory).is_dir():
        raise ProviderError('Choose an existing test directory so fixture/configuration scope is explicit.')
    chosen=[indexed[key] for key in selection]
    included={m['module']:m for m in chosen}
    # One hop of local imports; never import code into the API interpreter.
    for module in chosen:
        for node in ast.walk(module['tree']):
            names=[]
            if isinstance(node,ast.Import):
                names=[alias.name for alias in node.names]
            elif isinstance(node,ast.ImportFrom):
                prefix=module['module'].split('.')[:-node.level] if node.level else []
                name='.'.join(prefix+([node.module] if node.module else []))
                names=[name]+[name+'.'+alias.name for alias in node.names]
            for name in names:
                if name in modules:
                    included[name]=modules[name]
    total=sum(len(m['source']) for m in included.values())
    if total>250000:
        raise ProviderError('Selected modules and direct local imports exceed the context budget. Select a smaller batch.')
    fixtures=[]
    current=root/directory
    while current.is_relative_to(root):
        file=current/'conftest.py'
        if file.is_file():
            text=file.read_text(encoding='utf-8')
            if len(text)>12000:
                raise ProviderError('Fixture context is too large for this generation profile.')
            fixtures.append({'path':file.relative_to(root).as_posix(),'source':text})
        if current==root:
            break
        current=current.parent
    examples=[]
    for target in chosen:
        for file in list(root.rglob('test_'+Path(target['id']).stem+'.py'))[:1]:
            text=file.read_text(encoding='utf-8')
            examples.append({'path':file.relative_to(root).as_posix(),'source':text[:1500],'truncated':len(text)>1500})
    context={'selected':[{'path':m['id'],'module':m['module'],'public_symbols':m['symbols']} for m in chosen],
             'sources':[_source_entry(m,full=(m in chosen or total<=SOURCE_BUDGET)) for m in included.values()],
             'fixtures':fixtures,'existing_test_examples':examples,'scope':'selected modules, one-hop local imports and bounded test examples'}
    if len(json.dumps(context))>350000:
        raise ProviderError('Combined source/fixture context exceeds the generation budget.')
    return directory,context


# Characters of source the model reads in full; above this, imported helper modules are summarised so the module
# under test still fits the model's context window together with the answer.
SOURCE_BUDGET=60000


def outline(source):
    """Classes, functions and their signatures and first docstring lines, without bodies."""
    tree=ast.parse(source)
    lines=[]
    def visit(nodes,indent=''):
        for node in nodes:
            if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
                doc=(ast.get_docstring(node) or '').strip().splitlines()
                lines.append(f"{indent}def {node.name}({ast.unparse(node.args)})"+(f"  # {doc[0][:120]}" if doc else ''))
            elif isinstance(node,ast.ClassDef):
                doc=(ast.get_docstring(node) or '').strip().splitlines()
                lines.append(f"{indent}class {node.name}"+(f"  # {doc[0][:120]}" if doc else ''))
                visit(node.body,indent+'    ')
            elif isinstance(node,(ast.Assign,ast.AnnAssign)) and not indent:
                lines.append(ast.unparse(node)[:160])
    visit(tree.body)
    return '\n'.join(lines)


def boundaries(source,limit=40):
    """Comparisons against fixed numbers: where off-by-one and wrong-operator bugs hide."""
    try:
        tree=ast.parse(source)
    except SyntaxError:
        return []
    lines=source.splitlines()
    found=[]
    for node in ast.walk(tree):
        if isinstance(node,ast.Compare) and any(isinstance(c,ast.Constant) and type(c.value) in (int,float) for c in [node.left,*node.comparators]):
            found.append({'line':node.lineno,'condition':lines[node.lineno-1].strip()[:140]})
    unique={item['line']:item for item in found}
    return [{**item,'instruction':'test exactly at, just below and just above this value'} for item in list(unique.values())[:limit]]


def documented_rules(source,limit=40):
    """Rules stated in docstrings (bullets and must/should/never sentences): each needs a test checking every effect."""
    try:
        tree=ast.parse(source)
    except SyntaxError:
        return []
    rules=[]
    for node in [tree,*[n for n in ast.walk(tree) if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef))]]:
        doc=ast.get_docstring(node) or ''
        owner=getattr(node,'name','module')
        for line in doc.splitlines():
            text=line.strip().lstrip('-*• ').strip()
            if len(text)>12 and (line.strip()[:1] in '-*•' or any(w in text.lower() for w in (' must ',' should ',' never ',' always ',' only ',' at least ',' at most ',' otherwise '))):
                rules.append({'where':owner,'rule':text[:240]})
    unique=list({r['rule']:r for r in rules}.values())
    return unique[:limit]


def _source_entry(module,full):
    entry={'path':module['id'],'module':module['module'],'sha256':hashlib.sha256(module['source'].encode()).hexdigest()}
    if full:
        entry['source']=module['source']
    else:
        entry['outline']=outline(module['source'])
        entry['note']='Imported helper shown as an outline (signatures only) to fit the context; mock it rather than relying on its internals.'
    return entry


def saved_differently(target,code):
    """The project has another file at this path. The same test, saved into the project earlier, is no conflict."""
    return target.exists() and (not target.is_file() or target.read_text(encoding='utf-8',errors='replace').rstrip()!=str(code).rstrip())


def validate_proposal(snapshot,config,proposal,key):
    from .python_repository import relative
    metadata=proposal.get('metadata',{})
    relative(metadata.get('test_directory','.' ))  # rejects an unsafe test directory
    files=proposal.get('files')
    if not isinstance(files,list) or len(files)==0:
        raise ProviderError('Proposal must contain at least one generated test file.')
    root=snapshot.path/config['component_root']
    all_names=[]
    validated_files=[]

    def call_root(node):
        function=node.func
        while isinstance(function,ast.Attribute):
            function=function.value
        return function.id if isinstance(function,ast.Name) else None

    selected=metadata.get('context',{}).get('selected',[])
    all_imported={item['module']:set() for item in selected}
    all_calls=set()

    for f in files:
        file_path=f.get('path','')
        if not file_path:
            raise ProviderError('Each test file must specify a valid path.')
        code=f.get('content','')
        if saved_differently(root/file_path,code):
            raise ProviderError(f'The generated test path {file_path} already exists in this source revision with other content; no file was overwritten.')
        if not isinstance(code,str) or len(code)>250000:
            raise ProviderError(f'Generated code for {file_path} exceeds the supported test-file limit.')
        try:
            tree=ast.parse(code)
        except SyntaxError as failure:
            raise ProviderError(f'Generated tests in {file_path} are not valid Python: {failure}.') from failure
        functions=[node for node in tree.body if isinstance(node,ast.FunctionDef)]
        test_functions=[node for node in functions if node.name.startswith('test_')]
        file_names=[node.name for node in test_functions]
        if len(file_names)<1:
            raise ProviderError(f'File {file_path} must contain at least one test_ function.')
        duplicates=sorted(set(n for n in file_names if file_names.count(n)>1))
        if duplicates:
            raise ProviderError(f'File {file_path} contains duplicate test names: {", ".join(duplicates)}.')
        allowed=(ast.Import,ast.ImportFrom,ast.FunctionDef,ast.ClassDef,ast.Assign)
        invalid=[node for node in tree.body if not isinstance(node,allowed) and not (isinstance(node,ast.Expr) and isinstance(node.value,ast.Constant) and isinstance(node.value.value,str))]
        if invalid:
            raise ProviderError(f'Generated file {file_path} contains invalid top-level node: {type(invalid[0]).__name__}')
        for function in test_functions:
            if any(isinstance(n,ast.Attribute) and n.attr in {'skip','skipif','xfail'} for d in function.decorator_list for n in ast.walk(d)):
                raise ProviderError('Generated tests cannot hide execution with skip/xfail decorators.')
            assertions=[node for node in ast.walk(function) if isinstance(node,ast.Assert) and not isinstance(node.test,ast.Constant)]
            raises=any(isinstance(node,ast.Call) and (isinstance(node.func,ast.Attribute) and node.func.attr=='raises' or isinstance(node.func,ast.Name) and node.func.id=='raises') for node in ast.walk(function))
            if not assertions and not raises:
                raise ProviderError(f'Every generated test must assert behavior or check an expected exception ({function.name} in {file_path}).')
        
        public={item['module']:set(item.get('public_symbols',[])) for item in selected}
        def parents(module):
            parts=module.split('.')
            return {'.'.join(parts[:i]) for i in range(1,len(parts))}
        for node in tree.body:
            if isinstance(node,ast.ImportFrom) and node.level==0 and node.module in all_imported:
                all_imported[node.module].update(alias.asname or alias.name for alias in node.names if alias.name!='*')
            elif isinstance(node,ast.ImportFrom) and node.level==0 and node.module:
                # Packages often re-export: `from validators import email` uses validators/email.py.
                for module in all_imported:
                    if node.module in parents(module):
                        all_imported[module].update(alias.asname or alias.name for alias in node.names if alias.name in public[module] or alias.name==module.split('.')[-1])
            elif isinstance(node,ast.Import):
                for alias in node.names:
                    if alias.name in all_imported:
                        all_imported[alias.name].add(alias.asname or alias.name.split('.')[0])
                    for module in all_imported:
                        if alias.name in parents(module) and alias.asname is None:
                            all_imported[module].update(public[module])  # used as package.symbol(...)
        for f_node in functions:
            for node in ast.walk(f_node):
                if isinstance(node,ast.Call):
                    c=call_root(node)
                    if c: all_calls.add(c)
                elif isinstance(node,ast.Attribute):
                    all_calls.add(node.attr)
                elif isinstance(node,ast.Name):
                    all_calls.add(node.id)
        all_names.extend(file_names)
        content=code.rstrip()+'\n'
        validated_files.append({
            'path':file_path,
            'content':content,
            'sha256':hashlib.sha256(content.encode()).hexdigest()
        })
    if selected and any(not names or not names.intersection(all_calls) for names in all_imported.values()):
        raise ProviderError('Tests must import and exercise public APIs from every selected module, using their real import paths.')
    old={item['name']:item for item in metadata.get('scenarios',[])}
    scenarios=[old.get(name,{'name':name,'description':'Verified behavioral test '+name}) for name in all_names]
    return {'files':validated_files,
            'metadata':{**metadata,'scenarios':scenarios,'component_root':config['component_root']}}


SYSTEM_PROMPT = (
    'You are a principal test engineer. Write a rigorous pytest file for the selected module of a real project, derived from '
    'its documented and evident intended behaviour (docstrings, names, comments, constants), not from whatever the code happens to do. '
    'Cover three levels: (1) normal behaviour of every public function, class, method and property; (2) boundaries, invalid input '
    'and fault handling: None, zero, negatives, extremes, empty values, wrong types, exceptions via pytest.raises, simulated '
    'hardware/file/network failures with unittest.mock.patch; (3) multi-step workflows and state transitions across the component lifecycle. '
    'The number of tests follows the module: a tiny helper needs a few, a state machine needs many. No padding, no duplicates. '
    'FILE RULES: only imports, an optional module docstring and def test_ functions at top level; no classes, no module-level '
    'variables; build mocks and data inside each test. Use the real import paths and real API exactly as shown in the sources; '
    'never copy, redefine or mock the code under test. No skip/xfail, no network, no subprocesses, no environment access, no '
    'dependency installation. Use only installed packages, pytest and the standard library. Every test name is unique. '
    'If you are unsure what the correct behaviour is, test what the documentation states and do not invent rules. '
    'Every test must pass or fail on its own, in any order: if the module keeps state (module-level collections, counters, '
    'singletons, files) and offers a reset/clear function, call it at the start of every test, and never rely on ids or '
    'counts created by other tests. '
    'Use documented_rules: every rule needs at least one test that sets up the situation the rule describes and asserts EVERY '
    'effect the rule names (for example "stop the oven and switch the heater off" needs both assertions, with the heater '
    'turned on first so the check is meaningful). '
    'Never write a test that confirms behaviour a comment, TODO or name admits is wrong; assert the documented correct '
    'behaviour instead, so the defect shows up as a failing test. '
    'Use boundary_checklist: for each listed comparison against a fixed number, include inputs exactly at, just below and just '
    'above that value through the public API, with the documented expected result. '
    'Match documented return conventions exactly: if failures are reported by returning an error object, raising, or a falsy '
    'value, assert exactly that (e.g. `assert not result` or `isinstance(result, ErrorType)`), never `is False` unless documented. '
    'SCENARIOS: one per test, same names and order. Each description is a single plain-language sentence a non-programmer can '
    'verify, in the form "When <situation>, <component> should <expected outcome>." with concrete values, no code. '
    'title is one concise sentence. Return schema-valid JSON.')

GUI_TIP = ' For GUI code (PyQt/PySide/Tk), create widgets headless (QT_QPA_PLATFORM is already offscreen) and never start an event loop.'

# Project kinds and how their behaviour is tested without servers, windows or real hardware.
KIND_TIPS = {
    'fastapi': ('FastAPI/Starlette', ('fastapi', 'starlette'),
                ' API CODE: test endpoints in-process with `from fastapi.testclient import TestClient` (or starlette.testclient) '
                'and `client = TestClient(app)` inside each test; assert status codes, JSON bodies and validation errors (422) '
                'for missing/invalid fields; override dependencies via app.dependency_overrides when they reach databases or networks.'),
    'flask': ('Flask', ('flask',),
              ' API CODE: use `app.test_client()` inside each test (set app.config["TESTING"] = True); assert status codes and '
              'response JSON/text, including 404/405 and invalid input.'),
    'qt': ('Qt GUI', ('PyQt5', 'PyQt6', 'PySide2', 'PySide6'),
           ' GUI CODE: use the `qtbot` fixture from pytest-qt as a test parameter: create the widget, `qtbot.addWidget(w)`, '
           'simulate user actions with `qtbot.mouseClick(button, Qt.MouseButton.LeftButton)` / `qtbot.keyClicks(edit, text)`, '
           'and assert visible state (labels, enabled buttons, emitted signals via qtbot.waitSignal). Never call app.exec(). '
           'If creating a window connects to hardware or services in its constructor (DAQ, serial ports, sockets, cameras), '
           'patch those classes or connect methods with unittest.mock.patch before constructing the window, in every test, '
           'because real device drivers crash the process here. Mock hardware or device libraries so no real device is touched.'),
    'async': ('async', ('async def',),
              ' ASYNC CODE: mark coroutine tests with @pytest.mark.asyncio (pytest-asyncio is installed) or run them with asyncio.run.'),
    'cli': ('command line', ('argparse', 'click', 'typer'),
            ' CLI CODE: call the entry function with an argument list (or click.testing.CliRunner / typer.testing.CliRunner) and '
            'assert exit codes and printed output via capsys; never spawn subprocesses.'),
}


def project_kinds(text):
    return [key for key, (_, markers, _) in KIND_TIPS.items() if any(marker in text for marker in markers)]


def _request_plan(messages,policy,start_time):
    """Ask the model for a Plan, retrying once with the validation error. Returns (plan, raw_content, attempts)."""
    for attempt in range(2):
        remaining=policy.generation_seconds-(monotonic()-start_time)
        if remaining<=5:
            raise ProviderError('Test generation exceeded its time limit for this module.')
        try:
            from .python_quality import model_call
            plan=model_call(Plan,messages,min(300,remaining))
            tree=ast.parse(plan.test_code)
            names=[node.name for node in tree.body if isinstance(node,ast.FunctionDef)]
            duplicates=sorted(set(n for n in names if names.count(n)>1))
            if duplicates:
                raise ValueError('Duplicate test function names: '+', '.join(duplicates))
            if names!=[case.name for case in plan.scenarios]:
                # A bookkeeping mismatch is not worth losing a whole file: rebuild the list from the real tests.
                known={case.name:case.description for case in plan.scenarios}
                plan=plan.model_copy(update={'scenarios':[Case(name=n,description=known.get(n) or 'Verifies '+n.removeprefix('test_').replace('_',' ')+'.') for n in names if n.startswith('test_')]})
                if not plan.scenarios:
                    raise ValueError('The file contains no test_ functions.')
            return plan,attempt+1
        except (ValueError,KeyError,TypeError,SyntaxError) as failure:
            if attempt==1:
                raise ProviderError(f'The model did not return a valid test file after a retry: {str(failure)[:300]}') from failure
            note=('Your previous answer was cut off by the length limit. Return a more compact file that still covers the behaviour.'
                  if 'truncated' in str(failure).lower() else
                  f'Your previous answer was invalid: {str(failure)[:400]}. Follow the file and scenario rules exactly and return valid JSON.')
            messages=messages+[{'role':'user','content':note}]


def _shard(snapshot,config,environment,request,policy,file_path,trial,modules,tracer=None,quick=False):
    directory,context=context_for(snapshot,config,request)
    started=monotonic()
    source_text=json.dumps(context['sources'])[:400000]
    is_gui=any(token in source_text for token in ('PyQt','PySide','tkinter','QWidget'))
    installed=' '.join(environment['manifest'].get('packages',[])).lower()
    tips=''.join(KIND_TIPS[k][2] for k in project_kinds(source_text)
                 if not (k=='qt' and 'pytest-qt' not in installed) and not (k=='async' and 'pytest-asyncio' not in installed))
    messages=[{'role':'system','content':SYSTEM_PROMPT+(GUI_TIP if is_gui else '')+tips},
              {'role':'user','content':json.dumps({'intent':request['intent'],'context':context,
                  'boundary_checklist':boundaries(next((m['source'] for m in modules.values() if m['id']==request['selection'][0]),'')),
                  'documented_rules':documented_rules(next((m['source'] for m in modules.values() if m['id']==request['selection'][0]),'')),
                  'installed_packages':environment['manifest'].get('packages',[])[:80],'python':environment['manifest'].get('python')})}]
    plan,attempts=_request_plan(messages,policy,started)
    descriptions={case.name:case.description for case in plan.scenarios}
    record=None
    code=plan.test_code
    if trial is not None:
        from .python_quality import self_check,REPAIR_INSTRUCTION
        def repair(current,broken):
            listed=[{'test':name if name!='__file__' else '(whole file failed to load)','error':detail[-2500:]} for name,detail in broken.items()]
            follow=messages+[{'role':'assistant','content':json.dumps({'title':plan.title,'scenarios':[{'name':n,'description':descriptions.get(n,'')} for n in _names(current)],'test_code':current})},
                             {'role':'user','content':REPAIR_INSTRUCTION+'\nBroken tests:\n'+json.dumps(listed)}]
            fixed,_=_request_plan(follow,policy,monotonic())
            descriptions.update({case.name:case.description for case in fixed.scenarios})
            return fixed.test_code
        code,record=self_check(file_path,code,trial,repair,modules,policy,tracer,_spec_corrector(messages,plan,descriptions,policy))
    from .python_quality import finalize
    code=finalize(file_path,code,record)
    # Validate this file on its own so one module's problem never discards the other modules' tests.
    validate_proposal(snapshot,config,{'files':[{'path':file_path,'content':code}],'metadata':{'context':context,'test_directory':directory}},'check')
    scenarios=[{'name':name,'description':descriptions.get(name,'Verifies '+name.removeprefix('test_').replace('_',' ')+'.')} for name in _names(code)]
    files=[{'path':file_path,'content':code}];records=[record] if record else []
    if trial is not None and not quick:
        extra=_complete_coverage(snapshot,config,environment,policy,trial,modules,tracer,messages,request['selection'][0],
                                 code,file_path.removesuffix('.py')+'_paths.py',context,directory)
        if extra:
            files.append(extra[0]);scenarios+=extra[1];records.append(extra[2])
    return files,scenarios,context,directory,attempts,records,plan.title


COVERAGE_INSTRUCTION = (
    'The tests above never execute the numbered source lines listed below, so bugs there go unnoticed. Write ADDITIONAL tests, '
    'in a new file, that reach each listed block through the public API (choose inputs that take that branch: special values '
    'such as infinity, NaN, zero, negative, very large, boundaries exactly at a comparison, optional arguments, error paths) and '
    'assert the result the documentation and code intent require. Do not repeat the existing tests and do not reuse their names. '
    'Same file and scenario rules as before. Return schema-valid JSON.')


def _missing_blocks(source,missing,limit=30):
    """Group never-executed lines into readable blocks labelled with their enclosing function."""
    lines=source.splitlines()
    tree=ast.parse(source)
    spans=[(n.lineno,n.end_lineno,n.name) for n in ast.walk(tree) if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))]
    blocks=[]
    for number in sorted(missing):
        if blocks and number-blocks[-1][-1]<=2:
            blocks[-1].append(number)
        else:
            blocks.append([number])
    result=[]
    for block in blocks[:limit]:
        owner=[s for s in spans if s[0]<=block[0]<=s[1]]
        result.append({'function':owner[-1][2] if owner else '(module level)',
                       'lines':{n:lines[n-1].rstrip()[:160] for n in range(block[0],block[-1]+1) if 0<n<=len(lines)}})
    return result


def _complete_coverage(snapshot,config,environment,policy,trial,modules,tracer,messages,module_path,code,edge_path,context,directory):
    """One automatic round: tests aimed at lines the first draft never runs. Failure here never loses the main file."""
    from execution_core.contracts import report
    from .python_quality import finalize,remove_tests,self_check,REPAIR_INSTRUCTION
    try:
        outcome=trial([{'path':edge_path.replace('_paths.py','.py'),'content':code}])
        files_cov=(outcome.get('coverage') or {}).get('files',{})
        missing=files_cov.get(module_path,{}).get('lines_missing',[])
        source=next((m['source'] for m in modules.values() if m['id']==module_path),None)
        if not missing or source is None:
            return None
        blocks=_missing_blocks(source,missing)
        report('coverage',f'Adding tests for parts of {module_path.split("/")[-1]} the first tests did not reach…')
        follow=messages+[{'role':'assistant','content':json.dumps({'title':'existing tests','scenarios':[],'test_code':code})},
                         {'role':'user','content':COVERAGE_INSTRUCTION+'\nNever-executed blocks:\n'+json.dumps(blocks)}]
        plan,_=_request_plan(follow,policy,monotonic())
        extra=plan.test_code
        clashes=set(_names(extra))&set(_names(code))
        if clashes:
            extra=remove_tests(extra,clashes)
        if not _names(extra):
            return None
        descriptions={case.name:case.description for case in plan.scenarios}
        def repair(current,broken):
            again=follow+[{'role':'assistant','content':json.dumps({'title':plan.title,'scenarios':[{'name':n,'description':descriptions.get(n,'')} for n in _names(current)],'test_code':current})},
                          {'role':'user','content':REPAIR_INSTRUCTION+'\nBroken tests:\n'+json.dumps([{'test':n,'error':d[-2500:]} for n,d in broken.items()])}]
            fixed,_=_request_plan(again,policy,monotonic())
            descriptions.update({case.name:case.description for case in fixed.scenarios})
            return fixed.test_code
        extra,record=self_check(edge_path,extra,trial,repair,modules,policy,tracer,_spec_corrector(follow,plan,descriptions,policy))
        extra=finalize(edge_path,extra,record)
        validate_proposal(snapshot,config,{'files':[{'path':edge_path,'content':extra}],'metadata':{'context':context,'test_directory':directory}},'check')
        record['purpose']='coverage completion: paths the first draft never ran'
        return {'path':edge_path,'content':extra},[{'name':n,'description':descriptions.get(n,'Verifies '+n.removeprefix('test_').replace('_',' ')+'.')} for n in _names(extra)],record
    except ProviderError:
        return None


def _spec_corrector(messages,plan,descriptions,policy):
    def correct(current,items):
        from .python_quality import SPEC_INSTRUCTION
        follow=messages+[{'role':'assistant','content':json.dumps({'title':plan.title,'scenarios':[{'name':n,'description':descriptions.get(n,'')} for n in _names(current)],'test_code':current})},
                         {'role':'user','content':SPEC_INSTRUCTION+'\n'+json.dumps([{'test':i['test'],'documented_rule':i['requirement'],'reviewer_note':i['explanation']} for i in items])}]
        fixed,_=_request_plan(follow,policy,monotonic())
        descriptions.update({case.name:case.description for case in fixed.scenarios})
        return fixed.test_code
    return correct


def _names(code):
    return [node.name for node in ast.parse(code).body if isinstance(node,ast.FunctionDef) and node.name.startswith('test_')]


def generate(snapshot,config,environment,request,key,policy,trial=None,tracer=None):
    from .python_repository import relative
    from execution_core.contracts import report
    selection=request.get('selection',[])
    start=monotonic()
    root=snapshot.path/config['component_root']
    directory=relative(request.get('options',{}).get('test_directory','tests' if (root/'tests').is_dir() else '.'))
    _,modules=catalog(snapshot,config)
    files,scenarios,selected,checks,skipped=[],[],[],[],[]
    module_results=[]
    reuse=request.get('reuse') or {}
    quick=request.get('depth')=='quick'
    title=None
    for index,mod_id in enumerate(selection):
        source=next((m['source'] for m in modules.values() if m['id']==mod_id),'')
        sha=hashlib.sha256(source.encode()).hexdigest()
        earlier=reuse.get(mod_id+'@'+sha)
        if earlier and earlier.get('files') and not any(saved_differently(root/f['path'],f['content']) for f in earlier['files']):
            # This file has not changed since its tests were last written: reuse them instead of asking the AI again.
            report('generate',f'{mod_id} has not changed; reusing its tests ({index+1} of {len(selection)})…',index,len(selection))
            files+=earlier['files'];scenarios+=earlier.get('scenarios',[]);checks+=earlier.get('checks',[])
            selected+=earlier.get('selected',[]);module_results.append(earlier)
            continue
        report('generate',f'Writing tests for {mod_id} ({index+1} of {len(selection)})…',index,len(selection))
        if len(selection)==1:
            file_path=(directory+'/' if directory!='.' else '')+'test_tracefold_'+key+'.py'
        else:
            safe_name=mod_id.replace('/','_').replace('\\','_').removesuffix('.py')
            file_path=(directory+'/' if directory!='.' else '')+f'test_tracefold_{safe_name}_{key[:6]}.py'
        shard_request={'selection':[mod_id],'intent':request.get('intent'),'options':request.get('options',{})}
        try:
            shard_files,file_scenarios,context,_,_,shard_records,title=_shard(snapshot,config,environment,shard_request,policy,file_path,trial,modules,tracer,quick)
        except ProviderError as failure:
            if len(selection)==1:
                raise
            skipped.append({'module':mod_id,'reason':str(failure)[:600]})
            continue
        files.extend(shard_files);scenarios.extend(file_scenarios);selected.extend(context.get('selected',[]))
        checks.extend(shard_records)
        module_results.append({'module':mod_id,'sha':sha,'depth':'quick' if quick else 'thorough','files':shard_files,'scenarios':file_scenarios,'checks':shard_records,'selected':context.get('selected',[])})
        request.get('checkpoint',lambda item:None)(module_results[-1])
    if not files:
        raise ProviderError('No module produced a valid test file. '+'; '.join(f"{item['module']}: {item['reason'][:160]}" for item in skipped))
    suite_result={}
    if trial is not None:
        from .python_quality import suite_check
        files,suite_result=suite_check(files,checks,trial)
        kept={(f['path'],n) for f in files for n in _names(f['content'])}
        scenarios=[s for s in scenarios if any(s['name']==n for _,n in kept)]
        checks=[c for c in checks if any(c['path']==f['path'] for f in files)]
    report('generate','Final checks…',len(selection),len(selection))
    metadata={'title':title if len(selection)==1 else f'Draft tests for {len(files)} modules',
              'scenarios':scenarios,'context':{'selected':selected,'scope':'One module per generation call with one-hop local imports'},
              'test_directory':directory,'component_root':config['component_root'],'model':model_settings.model('test_model'),
              'skipped_modules':skipped,'self_check':checks,'suite_check':suite_result,'seconds':round(monotonic()-start,2),
              'depth':'quick' if quick else 'thorough','reused_modules':sum(1 for m in module_results if m in reuse.values()),
              'module_results':[{**m,'files':[f for f in files if f in m['files']]} for m in module_results]}
    return validate_proposal(snapshot,config,{'files':files,'metadata':metadata},key)


def review(snapshot,config,environment,suite,rejected,corrections,policy,trial=None,tracer=None):
    """Apply per-test review decisions. Test identifiers are 'path::name'."""
    from execution_core.contracts import report
    from .python_quality import CORRECTION_INSTRUCTION,remove_tests,self_check
    known={f"{file['path']}::{name}" for file in suite['files'] for name in _names(file['content'])}
    if not isinstance(rejected,list) or not isinstance(corrections,dict) or any(not isinstance(v,str) or not v.strip() or len(v)>2000 for v in corrections.values()):
        raise ProviderError('Review decisions are malformed.')
    unknown=(set(rejected)|set(corrections))-known
    if unknown:
        raise ProviderError('Review refers to tests that are not in this draft: '+', '.join(sorted(unknown))[:300])
    _,modules=catalog(snapshot,config)
    descriptions={item['name']:item['description'] for item in suite['metadata'].get('scenarios',[])}
    checks={item['path']:item for item in suite['metadata'].get('self_check',[])}
    files=[]
    for file in suite['files']:
        path,code=file['path'],file['content']
        drop={key.split('::',1)[1] for key in rejected if key.startswith(path+'::')}
        fix={key.split('::',1)[1]:text for key,text in corrections.items() if key.startswith(path+'::')}
        if drop:
            code=remove_tests(code,drop)
        if fix:
            report('review',f'Rewriting {len(fix)} test(s) as you described…')
            messages=[{'role':'system','content':SYSTEM_PROMPT},
                      {'role':'user','content':json.dumps({'sources':[{'path':m['id'],'source':m['source']} for m in modules.values()
                                                                       if m['module'] in code][:6]})},
                      {'role':'assistant','content':json.dumps({'title':suite['metadata'].get('title','Tests'),
                          'scenarios':[{'name':n,'description':descriptions.get(n,'')} for n in _names(code)],'test_code':code})},
                      {'role':'user','content':CORRECTION_INSTRUCTION+'\nCorrections:\n'+json.dumps([{'test':n,'correct_behaviour':t} for n,t in fix.items()])}]
            plan,_=_request_plan(messages,policy,monotonic())
            code=plan.test_code
            descriptions.update({case.name:case.description for case in plan.scenarios})
        if not _names(code):
            continue
        if (drop or fix) and trial is not None:
            def no_repair(current,broken):
                raise ProviderError('A corrected test crashes in its own code: '+'; '.join(sorted(broken))[:300]+'. Adjust the correction or reject the test.')
            code,record=self_check(path,code,trial,no_repair,modules,policy,tracer)
            from .python_quality import finalize
            code=finalize(path,code,record)
            checks[path]=record
        elif path in checks:
            checks[path]={**checks[path],'preview':{name:value for name,value in checks[path].get('preview',{}).items() if name in _names(code)}}
        files.append({'path':path,'content':code})
    if not files:
        raise ProviderError('Every test was rejected. Generate a new draft instead.')
    names={n for f in files for n in _names(f['content'])}
    metadata={**suite['metadata'],'scenarios':[{'name':n,'description':descriptions.get(n,'')} for f in files for n in _names(f['content'])],
              'self_check':[checks[f['path']] for f in files if f['path'] in checks],
              'review':{'rejected':sorted(rejected),'corrected':sorted(corrections),'kept':len(names)}}
    return {'files':files,'metadata':metadata}


STRENGTHEN_INSTRUCTION = (
    'The existing tests for this module run but miss real behaviour. Below are (a) small code changes that NO existing test '
    'detects and (b) product lines that no test executes. Write NEW tests only, in a new file, that would fail if any listed '
    'change were made and that exercise the listed lines, based on the documented and intended behaviour. Do not repeat '
    'existing tests and do not copy their names. Same file and scenario rules as before. Return schema-valid JSON.')


def strengthen(snapshot,config,environment,suite,strength,policy,key,trial=None,tracer=None):
    """Add tests aimed at surviving mutants and unexecuted lines; earlier tests are kept unchanged."""
    from .python_repository import relative
    from execution_core.contracts import report
    from .python_quality import self_check
    _,modules=catalog(snapshot,config)
    by_path={m['id']:m for m in modules.values()}
    gaps={}
    for item in strength.get('survivors',[]):
        gaps.setdefault(item['path'],{'survivors':[],'missing':[]})['survivors'].append({'line':item['line'],'code':item['code'],'undetected_change':item['change']})
    for path,lines in strength.get('missing_lines',{}).items():
        gaps.setdefault(path,{'survivors':[],'missing':[]})['missing']=lines[:120]
    gaps={path:gap for path,gap in gaps.items() if path in by_path}
    if not gaps:
        raise ProviderError('There are no surviving changes or unexecuted lines to target. The suite already checks everything that was measured.')
    directory=relative(suite['metadata'].get('test_directory','.'))
    existing_names={n for f in suite['files'] for n in _names(f['content'])}
    files=list(suite['files']);scenarios=list(suite['metadata'].get('scenarios',[]));checks=list(suite['metadata'].get('self_check',[]))
    skipped=[]
    for index,(path,gap) in enumerate(gaps.items()):
        report('strengthen',f'Writing tests for {len(gap["survivors"])} undetected change(s) and {len(gap["missing"])} untested line(s) in {path}…',index,len(gaps))
        module=by_path[path]
        lines=module['source'].splitlines()
        missing_code=[{'line':n,'code':lines[n-1].strip()[:160]} for n in gap['missing'] if 0<n<=len(lines)]
        stem=path.replace('/','_').removesuffix('.py')
        file_path=(directory+'/' if directory!='.' else '')+f'test_tracefold_{stem}_extra_{key[:6]}.py'
        related=[f for f in suite['files'] if module['module'] in f['content']][:3]
        messages=[{'role':'system','content':SYSTEM_PROMPT},
                  {'role':'user','content':json.dumps({'module':{'path':path,'import_as':module['module'],'source':module['source']},
                      'existing_tests':[{'path':f['path'],'source':f['content'][:40000]} for f in related],
                      'names_already_used':sorted(existing_names)[:300],
                      'undetected_changes':gap['survivors'][:40],'unexecuted_lines':missing_code[:120],
                      'installed_packages':environment['manifest'].get('packages',[])[:80]})},
                  {'role':'user','content':STRENGTHEN_INSTRUCTION}]
        try:
            plan,_=_request_plan(messages,policy,monotonic())
            code=plan.test_code
            clashes=set(_names(code))&existing_names
            if clashes:
                from .python_quality import remove_tests
                code=remove_tests(code,clashes)
            descriptions={case.name:case.description for case in plan.scenarios}
            record=None
            if trial is not None:
                def repair(current,broken):
                    from .python_quality import REPAIR_INSTRUCTION
                    follow=messages+[{'role':'assistant','content':json.dumps({'title':plan.title,'scenarios':[{'name':n,'description':descriptions.get(n,'')} for n in _names(current)],'test_code':current})},
                                     {'role':'user','content':REPAIR_INSTRUCTION+'\nBroken tests:\n'+json.dumps([{'test':n,'error':d[-2500:]} for n,d in broken.items()])}]
                    fixed,_=_request_plan(follow,policy,monotonic())
                    descriptions.update({case.name:case.description for case in fixed.scenarios})
                    return fixed.test_code
                code,record=self_check(file_path,code,trial,repair,modules,policy,tracer,_spec_corrector(messages,plan,descriptions,policy))
            from .python_quality import finalize
            code=finalize(file_path,code,record)
        except ProviderError as failure:
            skipped.append({'module':path,'reason':str(failure)[:600]})
            continue
        files.append({'path':file_path,'content':code})
        scenarios+=[{'name':n,'description':descriptions.get(n,'Verifies '+n.removeprefix('test_').replace('_',' ')+'.')} for n in _names(code)]
        existing_names|=set(_names(code))
        if record:
            checks.append(record)
    if len(files)==len(suite['files']):
        raise ProviderError('No additional tests could be produced. '+'; '.join(f"{s['module']}: {s['reason'][:160]}" for s in skipped))
    metadata={**suite['metadata'],'title':'Strengthened: '+str(suite['metadata'].get('title','tests'))[:150],'scenarios':scenarios,
              'self_check':checks,'skipped_modules':skipped,'strengthened_from':{'suite_id':suite['id'],'score':strength.get('score'),
              'previously_approved':[f['path'] for f in suite['files']]},'model':model_settings.model('test_model')}
    metadata.pop('review',None)
    return validate_proposal(snapshot,config,{'files':files,'metadata':metadata},key)
