import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from time import sleep
from unittest.mock import patch

from execution_core.contracts import ProviderError,Snapshot,Policy
from execution_core import service
from execution_core.service import ExecutionService
from tests.test_execution_core import ContractProvider
from providers.python_generation import context_for,validate_proposal,generate


class SuiteContractProvider(ContractProvider):
    capabilities=(*ContractProvider.capabilities,'generate-suites','run-approved-suites')
    calls=0
    failing=True
    def generation_context(self,*args): return {'targets':[{'id':'screen','label':'screen'}]}
    def generate_suite(self,snapshot,config,environment,request,key,policy):
        self.calls+=1
        return {'files':[{'path':'checks/contract.feature','content':'Then the total is 80'}], 'metadata':{'title':'Contract-only suite'}}
    def validate_suite(self,snapshot,config,proposal,key):
        return proposal
    def validate_suite_target(self,config,suite): pass
    def execute_suite(self,snapshot,config,environment,suite,policy):
        status='failed' if self.failing else 'passed'
        return {'exit_code':1 if self.failing else 0,'collected':['existing://screen','generated://total'],
                'tests':[{'id':'existing://screen','status':'passed','origin':'existing'},
                         {'id':'generated://total','status':status,'origin':'generated'}]}


class SuiteCoreTests(unittest.TestCase):
    def setUp(self):
        from sqlalchemy import create_engine
        self.temp=tempfile.TemporaryDirectory()
        self.engine=create_engine('sqlite:///'+str(Path(self.temp.name)/'store.db'))
        self.source=Snapshot('owner/repo','a'*40,Path(self.temp.name),'hash',1)
        self.provider=SuiteContractProvider()
        self.service=ExecutionService(self.engine,{self.provider.id:self.provider},lambda repo,ref:self.source)
        self.profile=self.service.create('owner/repo','main',self.provider.id,{'device_suite':'screen'})
        self.service.prepare(self.profile['id'],self.profile['profile_hash'])

    def tearDown(self):
        self.engine.dispose();self.temp.cleanup()

    def draft(self):
        return self.service.generate_suite(self.profile['id'],self.profile['profile_hash'],{'selection':['screen'],'intent':'Expected total is 80'})

    def test_finished_files_survive_a_stop_and_quick_never_replaces_thorough(self):
        def item(depth, name):
            return {'module': 'heat.c', 'sha': 's1', 'depth': depth, 'files': [{'path': name, 'content': ''}]}

        def stopped(snapshot, config, environment, request, key, policy):
            request['checkpoint'](item('quick', 'old'))
            request['checkpoint'](item('thorough', 'new'))  # one entry per file: the newest wins
            raise ProviderError('Stopped.')

        self.provider.generate_suite, original = stopped, self.provider.generate_suite
        with self.assertRaises(ProviderError):
            self.draft()
        self.assertEqual({k: v['files'][0]['path'] for k, v in self.service._reusable('owner/repo', 'thorough').items()}, {'heat.c@s1': 'new'})
        self.assertEqual(self.service._reusable('owner/other'), {})
        self.provider.generate_suite = lambda *a: {**original(*a), 'metadata': {'title': 't', 'depth': 'quick', 'module_results': [{k: v for k, v in item('', 'draft').items() if k != 'depth'}]}}
        self.draft()  # a saved draft takes over from the unfinished check
        self.assertEqual(self.service._reusable('owner/repo', 'quick')['heat.c@s1']['files'][0]['path'], 'draft')
        self.assertEqual(self.service._reusable('owner/repo', 'thorough'), {})
        self.service._keep('owner/repo', item('thorough', 'new')); self.service.forget('owner/repo')
        self.assertEqual(self.service._reusable('owner/repo', 'thorough'), {})

    def test_a_draft_of_one_file_leaves_the_other_finished_files_alone(self):
        for name in ('a.c', 'b.c'):
            self.service._keep('owner/repo', {'module': name, 'sha': 's1', 'depth': 'thorough', 'files': []})
        original = self.provider.generate_suite
        self.provider.generate_suite = lambda *a: {**original(*a), 'metadata': {'title': 't', 'depth': 'quick', 'module_results': [{'module': 'b.c', 'sha': 's1', 'files': []}]}}
        self.draft()
        self.assertEqual(set(self.service._reusable('owner/repo', 'thorough')), {'a.c@s1'})

    def test_a_long_silent_step_keeps_showing_that_it_is_alive(self):
        class Quick(service.Event):
            def wait(self, timeout=None):
                return super().wait(0.01)

        profile, token = self.service._claim(self.profile['id'], self.profile['profile_hash'], 'running')
        with patch.object(service, 'Event', Quick), self.service._alive_during(profile['id'], token):
            for _ in range(300):
                if 'heartbeat_epoch' in self.service.get(profile['id']):
                    break
                sleep(0.01)
        self.assertIn('heartbeat_epoch', self.service.get(profile['id']))

    def test_auto_pipeline_drafts_suite_and_never_self_approves(self):
        self.provider.failing = False
        result = self.service.auto_pipeline(self.profile['id'], self.profile['profile_hash'])
        self.assertEqual(result['runs'], [])
        suites = self.service.list_suites('owner/repo')
        self.assertEqual(len(suites), 1)
        self.assertEqual(suites[0]['state'], 'draft')
        self.assertEqual(result['draft_suite_id'], suites[0]['id'])
        draft = self.service.get_suite(result['draft_suite_id'])
        with self.assertRaises(ProviderError):
            self.service.run(self.profile['id'], self.profile['profile_hash'], draft['id'], draft['suite_hash'])
        approved = self.service.approve_suite(draft['id'], draft['suite_hash'])
        run = self.service.run(self.profile['id'], self.profile['profile_hash'], approved['id'], approved['suite_hash'])['runs'][-1]
        self.assertEqual(run['status'], 'passed')

    def test_generic_suite_review_edit_approval_and_fixed_version_replay(self):
        suite=self.draft()
        self.assertEqual(self.service.activity('owner/repo')[0]['suite_count'],1)
        for pair in [(suite['id'],None),(None,suite['suite_hash'])]:
            with self.assertRaises(ProviderError):self.service.run(self.profile['id'],self.profile['profile_hash'],*pair)
        with self.assertRaises(ProviderError):
            self.service.run(self.profile['id'],self.profile['profile_hash'],suite['id'],suite['suite_hash'])
        edited=self.service.revise_suite(suite['id'],suite['suite_hash'],[{'path':'checks/contract.feature','content':'Then the reviewed total is 80'}])
        self.assertNotEqual(edited['suite_hash'],suite['suite_hash'])
        with self.assertRaises(ProviderError): self.service.approve_suite(suite['id'],suite['suite_hash'])
        suite=self.service.approve_suite(suite['id'],edited['suite_hash'])
        with self.assertRaises(ProviderError): self.service.revise_suite(suite['id'],suite['suite_hash'],suite['files'])
        before=self.service.run(self.profile['id'],self.profile['profile_hash'],suite['id'],suite['suite_hash'])['runs'][-1]
        self.source=replace(self.source,revision='b'*40,content_hash='fixed-hash')
        fixed=self.service.create('owner/repo','fixed',self.provider.id,{'device_suite':'screen'})
        self.service.prepare(fixed['id'],fixed['profile_hash'])
        self.provider.failing=False
        after=self.service.run(fixed['id'],fixed['profile_hash'],suite['id'],suite['suite_hash'])['runs'][-1]
        self.assertEqual(before['status'],'failed');self.assertEqual(after['status'],'passed')
        self.assertEqual(after['suite_hash'],before['suite_hash'])
        self.assertTrue(after['comparison']['same_suite']);self.assertTrue(after['comparison']['source_changed'])
        self.assertEqual(after['comparison']['changes'],[{'id':'generated://total','before':'failed','after':'passed'}])
        self.assertEqual(self.provider.calls,1)
        reopened=ExecutionService(self.engine,{self.provider.id:self.provider},lambda repo,ref:self.source)
        self.assertEqual(reopened.get_suite(suite['id'])['files'],suite['files'])
        self.assertEqual(reopened.get(fixed['id'])['runs'][-1]['suite_hash'],suite['suite_hash'])

    def test_generation_failure_does_not_leave_profile_claimed(self):
        with patch.object(self.provider,'generate_suite',side_effect=ProviderError('Invalid model response')):
            with self.assertRaises(ProviderError): self.draft()
        self.assertEqual(self.service.get(self.profile['id'])['state'],'ready')


class RepositoryGenerationTests(unittest.TestCase):
    def test_context_retains_internal_imports_and_validates_real_module_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/'src/app').mkdir(parents=True);(root/'tests').mkdir()
            (root/'src/app/pricing.py').write_text('from .rules import factor\ndef price(x): return x*factor()')
            (root/'src/app/rules.py').write_text('FACTOR=2\ndef factor(): return FACTOR')
            snapshot=Snapshot('owner/repo','a'*40,root,'hash',2)
            config={'component_root':'.'}
            directory,context=context_for(snapshot,config,{'selection':['src/app/pricing.py'],'intent':'Return twice the amount','options':{'test_directory':'tests'}})
            self.assertEqual({item['module'] for item in context['sources']},{'app.pricing','app.rules'})
            metadata={'context':context,'test_directory':directory}
            code='from app.pricing import price\ndef test_zero(): assert price(0)==0\ndef test_one(): assert price(1)==2\ndef test_two(): assert price(2)==4\n'
            proposal={'files':[{'path':'tests/test_tracefold_key.py','content':code}],'metadata':metadata}
            self.assertEqual(validate_proposal(snapshot,config,proposal,'key')['files'][0]['content'],code)
            for bad in [code.replace('from app.pricing','from target'),code.replace('test_two','test_one'),code.replace('assert price(2)==4','assert True')]:
                with self.assertRaises(ProviderError):
                    validate_proposal(snapshot,config,{**proposal,'files':[{'path':'tests/test_tracefold_key.py','content':bad}]},'key')
            (root/'tests/test_tracefold_key.py').write_text('existing user tests')
            with self.assertRaises(ProviderError): validate_proposal(snapshot,config,proposal,'key')

    def test_generate_retries_with_explicit_structural_feedback(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'src/app').mkdir(parents=True)
            (root / 'tests').mkdir()
            (root / 'src/app/pricing.py').write_text('def price(x): return x * 2\n')
            snapshot = Snapshot('owner/repo', 'a' * 40, root, 'hash', 1)
            config = {'component_root': '.'}
            env = {'manifest': {'packages': ['pytest'], 'python': '3.11', 'suite_execution_version': 1}}
            req = {'selection': ['src/app/pricing.py'], 'intent': 'Check price outputs 2, 4, and 6.', 'options': {'test_directory': 'tests'}}

            invalid_code = (
                "from app.pricing import price\n"
                "def test_price(): assert price(1) == 2\n"
                "def test_price(): assert price(2) == 4\n"
                "def test_price(): assert price(3) == 6\n"
            )
            invalid_plan = {
                "title": "Duplicate tests",
                "scenarios": [
                    {"name": "test_price", "description": "One"},
                    {"name": "test_price", "description": "Two"},
                    {"name": "test_price", "description": "Three"},
                ],
                "test_code": invalid_code,
            }
            valid_code = (
                "from app.pricing import price\n"
                "def test_price_one(): assert price(1) == 2\n"
                "def test_price_two(): assert price(2) == 4\n"
                "def test_price_three(): assert price(3) == 6\n"
            )
            valid_plan = {
                "title": "Unique tests",
                "scenarios": [
                    {"name": "test_price_one", "description": "One"},
                    {"name": "test_price_two", "description": "Two"},
                    {"name": "test_price_three", "description": "Three"},
                ],
                "test_code": valid_code,
            }

            calls = []
            class MockOpener:
                def open(self, request, timeout=None):
                    body = json.loads(request.data.decode())
                    calls.append(body)
                    plan_dict = invalid_plan if len(calls) == 1 else valid_plan
                    raw = json.dumps({"done": True, "done_reason": "stop", "message": {"content": json.dumps(plan_dict)}}).encode()
                    class Resp:
                        def read(self, limit): return raw[:limit]
                        def __enter__(self): return self
                        def __exit__(self, *args): pass
                    return Resp()

            with patch('providers.python_quality.build_opener', return_value=MockOpener()):
                proposal = generate(snapshot, config, env, req, 'k1', Policy())

            self.assertEqual(len(calls), 2)
            self.assertIn("was invalid", calls[1]['messages'][-1]['content'])
            self.assertIn("Duplicate test function names", calls[1]['messages'][-1]['content'])
            self.assertEqual(proposal['files'][0]['content'], valid_code.rstrip() + '\n')

    def test_generate_fails_cleanly_after_retry_without_saving(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'src/app').mkdir(parents=True)
            (root / 'tests').mkdir()
            (root / 'src/app/pricing.py').write_text('def price(x): return x * 2\n')
            snapshot = Snapshot('owner/repo', 'a' * 40, root, 'hash', 1)
            config = {'component_root': '.'}
            env = {'manifest': {'packages': ['pytest'], 'python': '3.11', 'suite_execution_version': 1}}
            req = {'selection': ['src/app/pricing.py'], 'intent': 'Check price outputs 2, 4, and 6.', 'options': {'test_directory': 'tests'}}

            invalid_code = (
                "from app.pricing import price\n"
                "def test_price(): assert price(1) == 2\n"
                "def test_price(): assert price(2) == 4\n"
                "def test_price(): assert price(3) == 6\n"
            )
            invalid_plan = {
                "title": "Duplicate tests",
                "scenarios": [
                    {"name": "test_price", "description": "One"},
                    {"name": "test_price", "description": "Two"},
                    {"name": "test_price", "description": "Three"},
                ],
                "test_code": invalid_code,
            }

            calls = []
            class MockOpener:
                def open(self, request, timeout=None):
                    calls.append(request)
                    raw = json.dumps({"done": True, "done_reason": "stop", "message": {"content": json.dumps(invalid_plan)}}).encode()
                    class Resp:
                        def read(self, limit): return raw[:limit]
                        def __enter__(self): return self
                        def __exit__(self, *args): pass
                    return Resp()

            with patch('providers.python_quality.build_opener', return_value=MockOpener()):
                with self.assertRaises(ProviderError) as ctx:
                    generate(snapshot, config, env, req, 'k2', Policy())

            self.assertEqual(len(calls), 2)
            self.assertIn("did not return a valid test file after a retry", str(ctx.exception))
            self.assertFalse((root / 'tests/test_tracefold_k2.py').exists())


if __name__=='__main__': unittest.main()


class ReexportImportTests(unittest.TestCase):
    def test_package_level_imports_of_reexported_api_are_accepted(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/'src/vals').mkdir(parents=True)
            (root/'src/vals/__init__.py').write_text('from .email import email\n')
            (root/'src/vals/email.py').write_text('def email(v): return "@" in v\n')
            snapshot=Snapshot('o/r','a'*40,root,'h',2);config={'component_root':'.'}
            directory,context=context_for(snapshot,config,{'selection':['src/vals/email.py'],'intent':'x','options':{}})
            for code in ['from vals import email\ndef test_a(): assert email("a@b")\n',
                         'import vals\ndef test_a(): assert vals.email("a@b")\n']:
                validate_proposal(snapshot,config,{'files':[{'path':'test_tracefold_k.py','content':code}],'metadata':{'context':context,'test_directory':directory}},'k')
            with self.assertRaises(ProviderError):
                validate_proposal(snapshot,config,{'files':[{'path':'test_tracefold_k.py','content':'import os\ndef test_a(): assert os.sep\n'}],'metadata':{'context':context,'test_directory':directory}},'k')


class RestartRecoveryTests(unittest.TestCase):
    def test_profile_claimed_before_restart_is_released(self):
        from sqlalchemy import create_engine, update
        with tempfile.TemporaryDirectory() as temporary:
            engine=create_engine('sqlite:///'+str(Path(temporary)/'s.db'))
            source=Snapshot('o/r','a'*40,Path(temporary),'h',1)
            service=ExecutionService(engine,{SuiteContractProvider.id:SuiteContractProvider()},lambda r,f:source)
            profile=service.create('o/r','main',SuiteContractProvider.id,{'device_suite':'screen'})
            with engine.begin() as c:
                c.execute(update(service.profiles).values(state='running'))
            ExecutionService(engine,{SuiteContractProvider.id:SuiteContractProvider()},lambda r,f:source).release_interrupted()
            restored=service.get(profile['id'])
            self.assertEqual(restored['state'],'draft')
            self.assertIn('interrupted by a restart',restored['error'])
            engine.dispose()


class ReuseUnchangedModuleTests(unittest.TestCase):
    def test_tests_saved_into_the_project_can_run_again(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'vals.py').write_text('def email(x): return x\n')
            code = 'from vals import email\ndef test_a(): assert email("a@b")\n'
            (root / 'test_tracefold_k.py').write_text(code, newline='\r\n')
            proposal = {'files': [{'path': 'test_tracefold_k.py', 'content': code}], 'metadata': {'context': {'selected': [{'module': 'vals', 'public_symbols': ['email']}]}}}
            snapshot, config = Snapshot('local/x', 'a' * 40, root, 'hash', 1), {'component_root': '.'}
            self.assertEqual(len(validate_proposal(snapshot, config, proposal, 'k')['files']), 1)
            (root / 'test_tracefold_k.py').write_text('def test_mine(): assert 1\n')
            with self.assertRaisesRegex(ProviderError, 'with other content'):
                validate_proposal(snapshot, config, proposal, 'k')

    def test_unchanged_module_reuses_earlier_tests_without_model_calls(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/'src/app').mkdir(parents=True);(root/'tests').mkdir()
            source='def price(x): return x * 2\n'
            (root/'src/app/pricing.py').write_text(source)
            snapshot=Snapshot('o/r','a'*40,root,'h',1);config={'component_root':'.'}
            env={'manifest':{'packages':['pytest'],'python':'3.11','suite_execution_version':1}}
            code='from app.pricing import price\ndef test_double(): assert price(2) == 4\n'
            earlier={'module':'src/app/pricing.py','sha':hashlib.sha256(source.encode()).hexdigest(),
                     'files':[{'path':'tests/test_tracefold_old.py','content':code}],'scenarios':[{'name':'test_double','description':'doubles'}],
                     'checks':[],'selected':[{'path':'src/app/pricing.py','module':'app.pricing','public_symbols':['price']}]}
            req={'selection':['src/app/pricing.py'],'intent':'x','options':{'test_directory':'tests'},'reuse':{earlier['module']+'@'+earlier['sha']:earlier}}
            with patch('providers.python_quality.build_opener',side_effect=AssertionError('model must not be called')):
                proposal=generate(snapshot,config,env,req,'k3',Policy())
            self.assertEqual(proposal['files'][0]['path'],'tests/test_tracefold_old.py')
            self.assertEqual(proposal['metadata']['reused_modules'],1)
            (root/'src/app/pricing.py').write_text('def price(x): return x * 3\n')  # changed: reuse must not apply
            with patch('providers.python_quality.build_opener',side_effect=OSError('model called')):
                with self.assertRaises(ProviderError):
                    generate(snapshot,config,env,req,'k4',Policy())
