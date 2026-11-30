"""Bounded repository-context generation. Source inspection never imports project code."""
import ast
import hashlib
import json
import keyword
import os
from pathlib import Path
from time import monotonic
from urllib.request import Request,ProxyHandler,build_opener
from urllib.error import URLError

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
    return {'targets':[{'id':m['id'],'label':m['module'],'description':', '.join(m['symbols'][:12]) if m['symbols'] else 'Configuration & Constants'} for m in modules.values()],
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
             'sources':[{'path':m['id'],'module':m['module'],'source':m['source'],'sha256':hashlib.sha256(m['source'].encode()).hexdigest()} for m in included.values()],
             'fixtures':fixtures,'existing_test_examples':examples,'scope':'selected modules, one-hop local imports and bounded test examples'}
    if len(json.dumps(context))>350000:
        raise ProviderError('Combined source/fixture context exceeds the generation budget.')
    return directory,context


def validate_proposal(snapshot,config,proposal,key):
    from .python_repository import relative
    metadata=proposal.get('metadata',{})
    directory=relative(metadata.get('test_directory','.' ))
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
        if (root/file_path).exists():
            raise ProviderError(f'The generated test path {file_path} already exists in this source revision; no file was overwritten.')
        code=f.get('content','')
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
        
        for node in tree.body:
            if isinstance(node,ast.ImportFrom) and node.level==0 and node.module in all_imported:
                all_imported[node.module].update(alias.asname or alias.name for alias in node.names if alias.name!='*')
            elif isinstance(node,ast.Import):
                for alias in node.names:
                    if alias.name in all_imported:
                        all_imported[alias.name].add(alias.asname or alias.name.split('.')[0])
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
    'SCENARIOS: one per test, same names and order. Each description is a single plain-language sentence a non-programmer can '
    'verify, in the form "When <situation>, <component> should <expected outcome>." with concrete values, no code. '
    'title is one concise sentence. Return schema-valid JSON.')

GUI_TIP = ' For GUI code (PyQt/PySide/Tk), create widgets headless (QT_QPA_PLATFORM is already offscreen) and never start an event loop.'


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
                raise ValueError('Scenario names must exactly match the test functions, in order.')
            return plan,attempt+1
        except (ValueError,KeyError,TypeError,SyntaxError) as failure:
            if attempt==1:
                raise ProviderError(f'The model did not return a valid test file after a retry: {str(failure)[:300]}') from failure
            note=('Your previous answer was cut off by the length limit. Return a more compact file that still covers the behaviour.'
                  if 'truncated' in str(failure).lower() else
                  f'Your previous answer was invalid: {str(failure)[:400]}. Follow the file and scenario rules exactly and return valid JSON.')
            messages=messages+[{'role':'user','content':note}]


def _shard(snapshot,config,environment,request,policy,file_path,trial,modules,tracer=None):
    directory,context=context_for(snapshot,config,request)
    started=monotonic()
    is_gui=any(token in json.dumps(context['sources'])[:400000] for token in ('PyQt','PySide','tkinter','QWidget'))
    messages=[{'role':'system','content':SYSTEM_PROMPT+(GUI_TIP if is_gui else '')},
              {'role':'user','content':json.dumps({'intent':request['intent'],'context':context,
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
        code,record=self_check(file_path,code,trial,repair,modules,policy,tracer)
    scenarios=[{'name':name,'description':descriptions.get(name,'Verifies '+name.removeprefix('test_').replace('_',' ')+'.')} for name in _names(code)]
    return {'path':file_path,'content':code},scenarios,context,directory,attempts,record,plan.title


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
    title=None
    for index,mod_id in enumerate(selection):
        report('generate',f'Writing tests for {mod_id} ({index+1} of {len(selection)})…',index,len(selection))
        if len(selection)==1:
            file_path=(directory+'/' if directory!='.' else '')+'test_tracefold_'+key+'.py'
        else:
            safe_name=mod_id.replace('/','_').replace('\\','_').removesuffix('.py')
            file_path=(directory+'/' if directory!='.' else '')+f'test_tracefold_{safe_name}_{key[:6]}.py'
        shard_request={'selection':[mod_id],'intent':request.get('intent'),'options':request.get('options',{})}
        try:
            file,file_scenarios,context,_,_,record,title=_shard(snapshot,config,environment,shard_request,policy,file_path,trial,modules,tracer)
        except ProviderError as failure:
            if len(selection)==1:
                raise
            skipped.append({'module':mod_id,'reason':str(failure)[:600]})
            continue
        files.append(file);scenarios.extend(file_scenarios);selected.extend(context.get('selected',[]))
        if record:
            checks.append(record)
    if not files:
        raise ProviderError('No module produced a valid test file. '+'; '.join(f"{item['module']}: {item['reason'][:160]}" for item in skipped))
    report('generate','Validating the draft suite…',len(selection),len(selection))
    metadata={'title':title if len(selection)==1 else f'Draft tests for {len(files)} modules',
              'scenarios':scenarios,'context':{'selected':selected,'scope':'One module per generation call with one-hop local imports'},
              'test_directory':directory,'component_root':config['component_root'],'model':model_settings.model('test_model'),
              'skipped_modules':skipped,'self_check':checks,'seconds':round(monotonic()-start,2)}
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
            report('review',f'Rewriting {len(fix)} corrected test(s) in {path.split("/")[-1]}…')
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
