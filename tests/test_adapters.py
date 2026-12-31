"""Exercise real source transformations without builds or external writes."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import shutil
import tarfile
import unittest
from contextlib import nullcontext
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from configure import load_env, resolve, upsert
from project import Project, digest, bind_server_base


class ConfigurationTests(unittest.TestCase):
    def test_maven_file_credentials_survive_the_packaging_shell(self):
        for name in ('myscoutee','myscoutee-template'):
            with self.subTest(project=name), tempfile.TemporaryDirectory() as directory:
                path=Path(directory)/'gradle.properties'
                path.write_text('gpr.user=fixture-user\ngpr.key=fixture-token\n')
                with patch.dict(os.environ,{'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':name,
                        'LAB_GRADLE_PROPERTIES':str(path)},clear=True):
                    Project()
                    result=subprocess.run(['/bin/sh','-c',
                        'test "$GITHUB_ACTOR" = fixture-user && test "$GITHUB_TOKEN" = fixture-token'],
                        capture_output=True,text=True)
                    self.assertEqual(result.returncode,0)
                    self.assertEqual(result.stdout,'')

    def test_dotenv_never_executes_or_expands_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'.env'
            path.write_text('GROUP=myscoutee\nTEXT="$(touch never)"\nEMPTY=\n# comment\n')
            self.assertEqual(load_env(path),{'GROUP':'myscoutee','TEXT':'$(touch never)','EMPTY':''})
            self.assertFalse((Path(directory)/'never').exists())

    def test_public_defaults_and_private_file_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory); (path/'secret').write_text('private test value')
            self.assertEqual(resolve({'value':'public'}, {}, path),'public')
            self.assertEqual(resolve({'from_env':'KEY','from_file':True},{'KEY':'secret'},path),'private test value')
            with self.assertRaises(ValueError): resolve({'from_env':'KEY','required':True},{},path)

    def test_reconcile_is_idempotent_and_scoped(self):
        class API:
            def __init__(self): self.records=[]; self.writes=[]
            def api(self,method,path,payload=None):
                if method=='GET': return self.records
                self.writes.append((method,path,payload)); self.records=[payload]; return payload
        api=API()
        spec={'key':'TARGET','environment':'vmware','protected':True}
        upsert(api,'/projects/1',spec,'first')
        upsert(api,'/projects/1',spec,'first')
        self.assertEqual(len(api.writes),1)
        upsert(api,'/projects/1',spec,'second')
        self.assertEqual(api.writes[-1][0],'PUT')
        self.assertIn('filter%5Benvironment_scope%5D=vmware',api.writes[-1][1])


class CandidateTests(unittest.TestCase):
    def test_application_tests_follow_the_release_server_language(self):
        for language in ('go','java','rust'):
            with self.subTest(language=language), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{
                    'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':'myscoutee',
                    'LAB_MICROSERVICES_SOURCE':directory},clear=True):
                project=Project()
                project.release={'pipeline':'1'}
                with patch.object(project,'server_language',return_value=language), patch.object(project,'cmd') as command:
                    project.test()
                calls=[str(c.args) for c in command.call_args_list]
                self.assertEqual(any('run-backend-junit.sh' in c for c in calls),language=='java')
                self.assertEqual(any(':bootstrap-tests:test' in c for c in calls),language=='java')
                self.assertEqual(any('go-server.sh' in c and '--test' in c for c in calls),language=='go')
                self.assertTrue(any('seed-parity' in c for c in calls))


    def test_build_stops_on_unit_test_failures(self):
        for name in ('myscoutee-frontend', 'myscoutee-payment-simulator', 'myscoutee-backend'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                    'CI_PROJECT_DIR': directory, 'CI_PROJECT_NAME': name}, clear=True):
                project = Project()
                project.release = {'version': '1.6.1', 'pipeline': '1'}
                with patch.object(project, 'cmd', side_effect=RuntimeError('test failed')) as run:
                    with self.assertRaisesRegex(RuntimeError, 'test failed'):
                        project.build()
                    run.assert_called_once()
                    if name == 'myscoutee-backend':
                        self.assertEqual(Path(run.call_args.args[1]).name, 'go-server.sh')
                    else:
                        self.assertIn('test', run.call_args.args)
                    self.assertFalse((project.state / 'tests.json').exists())

    @unittest.skipUnless(shutil.which('git'), 'Native Git Pages integration')
    def test_pages_commit_uses_built_docs_without_cloning_or_source_files(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                'CI_PROJECT_DIR': directory, 'CI_PROJECT_NAME': 'myscoutee-frontend'}, clear=True):
            root=Path(directory)
            subprocess.run(['git','init','-q',str(root)],check=True)
            (root/'package.json').write_text('{"version":"1.5.0"}\n')
            subprocess.run(['git','-C',str(root),'add','package.json'],check=True)
            subprocess.run(['git','-C',str(root),'-c','user.name=Test',
                '-c','user.email=test@example.invalid','commit','-qm','source'],check=True)
            source=subprocess.check_output(['git','-C',str(root),'rev-parse','HEAD'],text=True).strip()
            candidate=Project()
            candidate.release={'version':'1.5.1','pipeline':'42','source':source}
            docs=root/'built-docs';docs.mkdir()
            (docs/'index.html').write_text('<h1>Pages</h1>')
            (docs/'.nojekyll').touch()
            archive=candidate.dist/'myscoutee-frontend-1.5.1-pages.tar.gz'
            with tarfile.open(archive,'w:gz') as output:
                for file in docs.iterdir(): output.add(file,arcname=file.name)
            first=candidate.pages_commit(None)
            files=subprocess.check_output(['git','-C',str(root),'ls-tree','-r','--name-only',first],text=True).splitlines()
            self.assertEqual(files,['docs/.nojekyll','docs/index.html'])
            self.assertEqual(candidate.pages_commit(first),first)
            (docs/'index.html').write_text('<h1>Updated</h1>')
            with tarfile.open(archive,'w:gz') as output:
                for file in docs.iterdir(): output.add(file,arcname=file.name)
            second=candidate.pages_commit(first)
            self.assertEqual(subprocess.check_output(['git','-C',str(root),'rev-parse',second+'^'],text=True).strip(),first)
            self.assertEqual(subprocess.check_output(['git','-C',str(root),'diff-tree',
                '--no-commit-id','--name-only','-r',second],text=True).splitlines(),['docs/index.html'])

    def test_pages_dispatch_requires_selected_master_and_checks_both_demo_archives(self):
        source='123456789abc'+'0'*28
        for name,web in [('myscoutee-frontend','angular'),('myscoutee-template','frontend/angular')]:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                    'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':name,'CI_DEFAULT_BRANCH':'master',
                    'GITHUB_EVENT_NAME':'workflow_dispatch','GITHUB_REF':'refs/heads/master',
                    'GITHUB_SHA':source,'GITHUB_REPOSITORY':'fssrepository/'+name,'GITHUB_RUN_ID':'14',
                    'GH_TOKEN':'fixture'},clear=True):
                project=Project()
                docs=project.root/web/'docs'
                docs.mkdir(parents=True)
                (docs.parent/'package.json').write_text('{"version":"1.6.1"}')
                (docs/'index.html').write_text(f'<base href="/{name}/">')
                (docs/'404.html').write_text(f"location.replace('/{name}/')")
                stamp=docs/'app-version.json'
                for env in ({'GITHUB_REF':'refs/heads/feature/demo'}, {'GITHUB_REF':'refs/tags/v1.6.1'},
                            {'GITHUB_EVENT_NAME':'push'}, {'GITHUB_REPOSITORY':'other/'+name}):
                    with patch.dict(os.environ,env), self.assertRaisesRegex(ValueError,'manually'):
                        project.pages(github_dispatch=True)
                with patch.object(project,'cmd',return_value='old'), self.assertRaisesRegex(ValueError,'checkout'):
                    project.github_pages_candidate()
                with patch.object(project,'cmd',return_value=source):
                    project.github_pages_candidate()
                self.assertEqual(project.release,{'source':source,'version':'1.6.1','pipeline':'14'})
                for version,sha in [('1.6.0',source[:12]),('1.6.1','bad'),('1.6.1',source[:12])]:
                    stamp.write_text(json.dumps({'version':version,'gitSha':sha}))
                    project.package_pages()
                    project.record_artifacts()
                    if version!='1.6.1' or sha!=source[:12]:
                        with self.assertRaisesRegex(ValueError,'Pages version'):
                            project.pages_commit(None,verify_demo=True)
                with patch('github_cli.ensure'), patch.object(project,'github_api') as api, \
                     patch.object(project,'cmd') as command:
                    def git(*args,**kwargs):
                        if 'ls-remote' in args:
                            return source if args[-1]=='refs/heads/master' else ''
                        if 'commit-tree' in args: return 'demo'
                        return source
                    command.side_effect=git
                    api.return_value={'build_type':'legacy','source':{'branch':'none','path':'/'}}
                    with self.assertRaisesRegex(ValueError,'Settings > Pages'):
                        project.pages(github_dispatch=True)
                    self.assertTrue(any(c.args[-1]=='demo:refs/heads/gh-pages' for c in command.call_args_list))
                    api.assert_called_once_with('GET','repos/fssrepository/'+name+'/pages')
                    api.return_value={'build_type':'legacy','source':{'branch':'gh-pages','path':'/docs'}}
                    project.pages(github_dispatch=True)
                    api.assert_called_with('POST','repos/fssrepository/'+name+'/pages/builds')
                    command.side_effect=[source,'advanced']
                    with self.assertRaisesRegex(ValueError,'default branch changed'):
                        project.pages(github_dispatch=True)
                    self.assertFalse((project.state/'github-askpass').exists())

    def test_pages_requires_github_cli_before_preparing_publication(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                'CI_PROJECT_DIR': directory, 'CI_PROJECT_NAME': 'myscoutee-frontend',
                'CI_PROJECT_ID': '12', 'GH_TOKEN': 'fixture',
                'LAB_GITHUB_REPOSITORY': 'example/myscoutee-frontend'}, clear=True):
            candidate = Project()
            candidate.release = {'version': '1.5.1', 'pipeline': '42'}
            with patch.object(candidate, 'verify_artifacts'), \
                    patch('github_cli.ensure', side_effect=ValueError('GitHub CLI unavailable')) as ensure, \
                    patch.object(candidate, 'cmd') as command:
                with self.assertRaisesRegex(ValueError, 'GitHub CLI unavailable'):
                    candidate.pages()
            ensure.assert_called_once_with()
            command.assert_not_called()
            self.assertFalse((candidate.state / 'pages-publish').exists())

    def test_infra_start_reconciles_terraform_without_building_application(self):
        for name in ('myscoutee', 'myscoutee-template'):
            with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                    'CI_PROJECT_DIR': directory, 'CI_PROJECT_NAME': name,
                    'LAB_MICROSERVICES_SOURCE': '/owned/runtime'}, clear=True):
                candidate = Project()
                with patch.object(candidate, 'kvm_runtime', return_value=nullcontext()), \
                     patch('infra_assets.publish') as publish, patch('infra_assets.restore') as restore, \
                     patch.object(candidate, 'cmd') as command:
                    candidate.infra_start()
                publish.assert_called_once_with(candidate)
                restore.assert_called_once_with(candidate)
                self.assertEqual([tuple(map(str, call.args)) for call in command.call_args_list], [
                    ('python3', '/owned/runtime/tools/host.py', 'start'),
                    ('python3', '/owned/runtime/tools/vm.py', 'start')])

    def test_infrastructure_controls_reuse_the_ci_runtime_and_guest_owner(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                'CI_PROJECT_DIR':directory, 'CI_PROJECT_NAME':'myscoutee-template',
                'LAB_MICROSERVICES_SOURCE':'/runtime'}, clear=True):
            project = Project()
            with patch.object(project, 'kvm_runtime', return_value=nullcontext()) as runtime, \
                 patch.object(project, 'cmd') as command, patch('infra_assets.restore') as restore:
                project.infra_verify()
                project.infra_destroy()
                restore.assert_called_once_with(project)
                self.assertEqual([call.kwargs for call in runtime.call_args_list],
                                 [{'infrastructure':True}]*2)
                self.assertEqual([call.args[-1] for call in command.call_args_list], ['verify','destroy'])

    def test_kvm_retry_report_does_not_change_immutable_delivery_files(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                'CI_PROJECT_DIR': directory, 'CI_PROJECT_NAME': 'myscoutee',
                'LAB_MICROSERVICES_SOURCE': '/owned/runtime'}, clear=True):
            candidate = Project()
            lock = candidate.root / 'config/microservices/deploy/images.go.lock.json'
            lock.parent.mkdir(parents=True)
            lock.write_text(json.dumps({'images': {'help': {'source': 'help:1', 'id': 'sha256:original'}}}))
            plan = candidate.root / 'server/build/microservices/assembly-image-plan.json'
            plan.parent.mkdir(parents=True)
            with patch.object(candidate, 'verify_artifacts'), \
                 patch.object(candidate, 'kvm_runtime', return_value=nullcontext()), \
                 patch.object(candidate, 'cmd'):
                for action in ('build', 'reuse'):
                    lock.write_text(json.dumps({'images': {'help': {'source': 'help:1', 'id': 'sha256:original',
                        'sourceDigests': [] if action == 'build' else ['registry.example/help@sha256:published']}}}))
                    plan.write_text(json.dumps({'help': {'inputFingerprint': 'a' * 64, 'action': action}}))
                    candidate.kvm()
                    self.assertFalse((candidate.dist / 'kvm-assembly-plan.json').exists())
                    self.assertEqual(json.loads((candidate.state / 'kvm-assembly-plan.json').read_text())['help']['action'], action)
                    manifest = (candidate.state / 'artifact-manifest.json').read_bytes()
                    if action == 'build': initial = manifest
                    else: self.assertEqual(manifest, initial)
                lock.write_text(json.dumps({'images': {'help': {'source': 'help:1', 'id': 'sha256:changed'}}}))
                with self.assertRaisesRegex(ValueError, 'image identities changed'):
                    candidate.kvm()

    def test_local_registry_contains_releases_not_candidate_versions(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                'CI_PROJECT_DIR': directory, 'CI_PROJECT_NAME': 'myscoutee',
                'CI_REGISTRY': 'registry.test', 'CI_REGISTRY_IMAGE': 'registry.test/product',
                'CI_REGISTRY_USER': 'fixture', 'CI_REGISTRY_PASSWORD': 'fixture'}, clear=True):
            candidate = Project()
            candidate.release = {'version': '1.5.1', 'pipeline': '42'}
            for filename,service in [('images.json','nginx'),('kvm-images.json','help')]:
                (candidate.state / filename).write_text(json.dumps([
                    {'service': service, 'imageId': 'sha256:original'}]))
            with patch.object(candidate, 'cmd', return_value='sha256:original') as command:
                candidate.publish_local_images()
            pushed = [call.args[2] for call in command.call_args_list if call.args[:2] == ('docker', 'push')]
            self.assertEqual(pushed, ['registry.test/product/release/nginx:1.5.1',
                                     'registry.test/product/kvm/help:1.5.1'])

    def test_kvm_verification_uses_the_existing_native_owner(self):
        for name in ('myscoutee','myscoutee-template'):
            with self.subTest(project=name), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{
                    'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':name,'LAB_TARGET':'kvm',
                    'LAB_VERIFY_URL':'http://wrong-environment.invalid',
                    'LAB_MICROSERVICES_SOURCE':'/owned/runtime'},clear=True):
                candidate=Project(); candidate.release={'version':'1.5.1'}
                with patch.object(candidate,'packaging_command') as command, \
                     patch.object(candidate,'kvm_runtime',return_value=nullcontext()) as runtime, \
                     patch.object(candidate,'cmd') as native:
                    with self.assertRaisesRegex(ValueError,'not successfully deployed'): candidate.verify()
                    command.assert_not_called()
                    (candidate.state/'deployed-kvm.json').write_text(json.dumps({
                        'target':'kvm','version':'1.5.1','installed':True,'url':'http://127.0.0.1:18029'}))
                    candidate.verify()
                    command.assert_not_called()
                    runtime.assert_called_once()
                    native.assert_called_once_with('python3',Path('/owned/runtime/tools/check-public.py'))

    def test_application_release_keeps_artifacts_in_its_own_repository(self):
        for name in ('myscoutee', 'myscoutee-template'):
            repository = 'example/' + name
            environment = {'CI_PROJECT_NAME': name, 'CI_PROJECT_ID': '14',
                'CI_COMMIT_BRANCH': 'master', 'CI_DEFAULT_BRANCH': 'master',
                'CI_API_V4_URL': 'https://gitlab.invalid/api/v4', 'GH_TOKEN': 'test',
                'LAB_SIGNING_KEY': 'provided-key', 'LAB_GITHUB_REPOSITORY': repository,
                'LAB_GITHUB_RELEASE_REPOSITORY': 'example/public-frontend'}
            with self.subTest(project=name), tempfile.TemporaryDirectory() as directory, \
                    patch.dict(os.environ, {**environment, 'CI_PROJECT_DIR': directory}, clear=True):
                candidate = Project()
                candidate.release = {'version': '1.5.1', 'delivery': 'partial'}
                self.assertEqual(candidate.frontend_dir, 'frontend/angular')
                package = name
                policy = candidate.root / 'config/packaging/release-project.json'
                policy.parent.mkdir(parents=True)
                policy.write_text(json.dumps({'packageName': package}))
                artifact = candidate.dist / (package + '-client-tools_1.5.1.tar.gz')
                artifact.write_bytes(b'tested package')
                self.assertEqual(candidate.github_release_assets(), [])
                deb = candidate.dist / (package + '_1.5.1_amd64.deb')
                deb.write_bytes(b'already packaged DEB')
                manifest = candidate.dist / (package + '-release_1.5.1.json')
                manifest.write_text('{}')
                def command(*args, **kwargs):
                    if 'matching-refs' in str(args): return '[]'
                    if args[:2] == ('git', 'rev-parse'): return 'a' * 40
                    return ''
                with patch('github_cli.ensure'), patch('project.api', return_value=[]) as api, \
                        patch.object(candidate, 'verify_artifacts'), \
                        patch.object(candidate, 'packaging_command'), \
                        patch.object(candidate, 'seal_partial'), \
                        patch.object(candidate, 'sign_deb') as sign_deb, \
                        patch.object(candidate, 'snapshot'), \
                        patch.object(candidate, 'merge_release') as merge, \
                        patch.object(candidate, 'push_tag') as gitlab_tag, \
                        patch.object(candidate, 'push_github_tag') as github_tag, \
                        patch.object(candidate, 'upload') as upload, \
                        patch.object(candidate, 'cmd', side_effect=command) as calls:
                    candidate.release_phase()
                gitlab_tag.assert_called_once_with('v1.5.1')
                merge.assert_called_once_with()
                github_tag.assert_called_once_with(repository, 'v1.5.1')
                sign_deb.assert_called_once_with()
                self.assertEqual({c.args[0] for c in upload.call_args_list}, {artifact, deb, manifest})
                self.assertTrue(all('/packages/generic/'+name+'/1.5.1/' in c.args[1] for c in upload.call_args_list))
                publications = [c.args for c in calls.call_args_list
                                if c.args[:3] == ('gh', 'release', 'create')]
                self.assertEqual(len(publications), 1)
                self.assertNotIn(artifact, publications[0])
                self.assertIn(manifest, publications[0])
                self.assertIn(deb, publications[0])
                self.assertEqual(publications[0][publications[0].index('--repo') + 1], repository)
                self.assertFalse(any('public-frontend' in str(c.args) for c in calls.call_args_list))
                self.assertEqual(api.call_args.args[:2], ('POST', '/projects/14/releases'))
                self.assertEqual(json.loads((candidate.state / 'published.json').read_text())['version'], '1.5.1')

    def test_image_projects_publish_the_recorded_build_without_rebuilding(self):
        for name in ('myscoutee-nginx','myscoutee-mcp','myscoutee-registry','myscoutee-payment-simulator'):
            with self.subTest(project=name), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                    'CI_PROJECT_NAME':name,'CI_PROJECT_DIR':directory,'CI_PROJECT_ID':'9',
                    'CI_COMMIT_BRANCH':'master','CI_DEFAULT_BRANCH':'master',
                    'CI_API_V4_URL':'https://gitlab.test/api/v4', 'GH_TOKEN':'fixture',
                    'LAB_GITHUB_REPOSITORY':'example/'+name},clear=True):
                candidate=Project(); candidate.release={'version':'1.5.1'}
                reference='ghcr.io/example/'+name+':1.5.1'
                (candidate.state/'images.json').write_text(json.dumps([
                    {'reference':reference,'imageId':'sha256:built'}]))
                def command(*args,**kwargs):
                    if 'matching-refs' in str(args): return '[]'
                    if args[:3]==('docker','image','inspect'):
                        return 'sha256:built' if '{{.Id}}' in args else reference+'@sha256:digest'
                    return 'a'*40 if args[:2]==('git','rev-parse') else ''
                with patch('github_cli.ensure'), patch('project.api',return_value=[]), \
                        patch.object(candidate,'verify_artifacts'),patch.object(candidate,'snapshot'), \
                        patch.object(candidate,'publish_local_images') as local, \
                        patch.object(candidate,'push_tag'),patch.object(candidate,'push_github_tag'), \
                        patch.object(candidate,'upload'),patch.object(candidate,'merge_release'), \
                        patch.object(candidate,'cmd',side_effect=command) as calls:
                    candidate.release_phase()
                operations=[c.args for c in calls.call_args_list]
                self.assertIn(('docker','push',reference),operations)
                self.assertIn(('docker','pull',reference),operations)
                self.assertFalse(any(c[:3]==('gh','release','create') for c in operations))
                self.assertFalse(any(c[:2]==('docker','build') for c in operations))
                local.assert_called_once_with()
                self.assertEqual(json.loads((candidate.dist/'published-images.json').read_text())['images'][0]['imageId'],'sha256:built')

    def test_github_assets_exclude_registry_and_build_archives(self):
        for name,expected in [('myscoutee-client',['myscoutee-client-1.5.1.zip']),
                              ('myscoutee-client-admin',['myscoutee-client-admin_1.5.1_all.deb']),
                              ('myscoutee-components',[]),('myscoutee-frontend',[]),
                              ('myscoutee-base',[]),('myscoutee-packaging',[])]:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory, patch.dict(
                    os.environ,{'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':name},clear=True):
                candidate=Project()
                candidate.release={'version':'1.5.1'}
                for suffix in ('-1.5.1-maven.zip','-1.5.1.zip','-1.5.1.tgz','-1.5.1-pages.tar.gz',
                               '-1.5.1.tar','_1.5.1_all.deb','_1.5.0_all.deb'):
                    (candidate.dist/(name+suffix)).touch()
                self.assertEqual([p.name for p in candidate.github_release_assets()],expected)

    def test_only_the_selected_server_package_is_a_release_asset(self):
        for name in ('myscoutee','myscoutee-template'):
            with self.subTest(project=name), tempfile.TemporaryDirectory() as directory, patch.dict(
                    os.environ,{'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':name},clear=True):
                candidate=Project(); candidate.release={'version':'1.6.0'}
                policy=candidate.root/'config/packaging/release-project.json'
                policy.parent.mkdir(parents=True)
                package = name
                policy.write_text(json.dumps({'packageName':package}))
                with patch.object(candidate,'server_suffix',return_value='-go'):
                    for suffix in ('','-java','-rust'):
                        (candidate.dist/f'{package}_1.6.0{suffix}_amd64.deb').touch()
                    self.assertEqual(candidate.github_release_assets(),[])
                    selected=candidate.dist/f'{package}_1.6.0-go_amd64.deb'
                    selected.touch()
                    self.assertEqual(candidate.github_release_assets(),[selected])
                    for suffix in ('','-java','-go','-rust'):
                        (candidate.dist/f'{package}-release_1.6.0{suffix}.json').touch()
                        (candidate.dist/f'myscoutee-update{suffix}.json').touch()
                    self.assertEqual(candidate.github_release_assets(), [
                        selected, candidate.dist/f'{package}-release_1.6.0-go.json',
                        candidate.dist/'myscoutee-update-go.json'])

    def test_application_records_separately_released_images_without_rebuilding(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{
            'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':'myscoutee'},clear=True):
            candidate=Project(); candidate.release={'version':'1.5.1'}
            policy=candidate.root/'config/packaging/release-project.json'; policy.parent.mkdir(parents=True)
            policy.write_text(json.dumps({'images':[{'service':'registry-demo','container':'registry-demo','repository':'myscoutee-registry','tagSuffix':'prod'}]}))
            source='ghcr.io/example/registry:1.5.0@sha256:'+'a'*64
            def execute(*args,**kwargs):
                if args[:2]==('docker','compose'): return json.dumps({'services':{'registry':{'container_name':'registry-demo','image':source}}})
                if args[:3]==('docker','image','inspect'): return 'sha256:'+'b'*64
                return ''
            with patch.object(candidate,'cmd',side_effect=execute) as command:
                candidate.capture_application_images()
            self.assertIn(('docker','pull',source),[call.args for call in command.call_args_list])
            self.assertIn(('docker','tag',source,'myscoutee-registry:1.5.1-prod'),[call.args for call in command.call_args_list])
            self.assertEqual(json.loads((candidate.state/'images.json').read_text())[0]['source'],source)
            source='ghcr.io/example/registry:latest'
            with patch.object(candidate,'cmd',side_effect=execute) as command:
                with self.assertRaisesRegex(ValueError,'digest-pinned'): candidate.capture_application_images()
            self.assertEqual(command.call_count,1)

    def test_feature_release_stops_before_artifacts_or_external_writes(self):
        for name in ('myscoutee','myscoutee-template'):
            with self.subTest(project=name), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{
                'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':name,
                'CI_COMMIT_BRANCH':'feature/MSC-129-ci-1.5.1','CI_DEFAULT_BRANCH':'master'},clear=True):
                candidate=Project()
                with patch.object(candidate,'verify_artifacts') as verify, patch.object(candidate,'cmd') as command:
                    with self.assertRaisesRegex(ValueError,'cannot be released'): candidate.release_phase()
                verify.assert_not_called(); command.assert_not_called()

    @unittest.skipUnless(shutil.which('git'), 'Native Git prepare integration')
    def test_base_version_belongs_to_the_java_source_owner(self):
        for name, folder in [('myscoutee-backend','java'), ('myscoutee-template','server/app/java')]:
            with self.subTest(project=name), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{
                    'CI_PROJECT_DIR':directory, 'CI_PROJECT_NAME':name,
                    'LAB_UPSTREAM_PROJECT':'myscoutee-base', 'LAB_UPSTREAM_VERSION':'1.5.2'}, clear=True):
                versions=Path(directory)/folder/'gradle/libs.versions.toml'
                versions.parent.mkdir(parents=True)
                versions.write_text('[versions]\nbase = "1.5.0"\n')
                Project().consume_upstream()
                self.assertEqual(versions.read_text(),'[versions]\nbase = "1.5.2"\n')
                os.environ['LAB_UPSTREAM_VERSION']='1.6.0'
                Project().consume_upstream()
                self.assertEqual(versions.read_text(),'[versions]\nbase = "1.6.0-java"\n')

    def test_component_archives_require_both_versions_and_reject_a_swapped_package(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                'CI_PROJECT_DIR': directory, 'CI_PROJECT_NAME': 'myscoutee-components','BASE_TARGETS':'all'}, clear=True):
            root = Path(directory)
            name = '@fssrepository/myscoutee-components'
            (root/'package.json').write_text(json.dumps({'name': name}))
            project = Project()
            project.release = {'version': '1.6.2'}
            archives = []
            for target, version in [('angular', '1.6.2-angular'), ('react', '1.6.2-react')]:
                output = root/'build/packages'/target
                output.mkdir(parents=True)
                path = output/('fssrepository-myscoutee-components-'+version+'.tgz')
                payload = json.dumps({'name': name, 'version': version}).encode()
                with tarfile.open(path, 'w:gz') as package:
                    info = tarfile.TarInfo('package/package.json')
                    info.size = len(payload)
                    package.addfile(info, io.BytesIO(payload))
                archives.append(path)
                if target == 'angular':
                    self.assertEqual([entry[2] for entry in project.component_archives()], ['1.6.2-angular'])
                    project.spec['targets']=['react','angular']
                    with self.assertRaises(FileNotFoundError):
                        project.component_archives()
            self.assertEqual([entry[2] for entry in project.component_archives()], ['1.6.2-react', '1.6.2-angular'])
            shutil.copyfile(*archives)
            with self.assertRaisesRegex(ValueError, 'Wrong Components package'):
                project.component_archives()

    def test_components_updates_keep_react_and_angular_pins_separate(self):
        for consumer in ('myscoutee-base', 'myscoutee-template'):
            package = '@fssrepository/myscoutee-components'
            with self.subTest(consumer=consumer), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                    'CI_PROJECT_DIR': directory, 'CI_PROJECT_NAME': consumer, 'FRONTEND_FRAMEWORK': 'react',
                    'BASE_TARGETS':'all', 'LAB_UPSTREAM_PROJECT': 'myscoutee-components', 'LAB_UPSTREAM_VERSION': '1.6.2',
                    'LAB_UPSTREAM_PACKAGE': package}, clear=True):
                section = 'peerDependencies' if consumer == 'myscoutee-base' else 'dependencies'
                root = Path(directory)/'frontend'
                for framework in ('angular', 'react'):
                    (root/framework).mkdir(parents=True)
                    (root/framework/'package.json').write_text(json.dumps({section: {package: '1.6.1-' + framework}}))
                project = Project()
                if consumer=='myscoutee-base': project.spec['targets']=['angular','react']
                with patch.object(project, 'npm') as install:
                    project.consume_upstream()
                    self.assertEqual(install.call_count, 2 if consumer == 'myscoutee-base' else 1)
                angular = '1.6.2-angular' if consumer == 'myscoutee-base' else '1.6.1-angular'
                for framework, pin in [('angular', angular), ('react', '1.6.2-react')]:
                    manifest = json.loads((root/framework/'package.json').read_text())
                    self.assertEqual(manifest[section][package], pin)

    def test_base_upgrade_applies_its_exact_components_peer_to_the_selected_frontend(self):
        for consumer, folder, target in [('myscoutee-frontend', 'angular', 'angular'),
                                          ('myscoutee-template', 'frontend/react', 'react')]:
            with self.subTest(consumer=consumer), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                    'CI_PROJECT_DIR': directory, 'CI_PROJECT_NAME': consumer, 'FRONTEND_FRAMEWORK': target,
                    'LAB_UPSTREAM_PROJECT': 'myscoutee-base', 'LAB_UPSTREAM_VERSION': '1.7.0'}, clear=True):
                project = Project()
                web = Path(directory) / folder
                web.mkdir(parents=True)
                base = '@fssrepository/myscoutee-base'
                components = '@fssrepository/myscoutee-components'
                manifest = web / 'package.json'
                manifest.write_text(json.dumps({'dependencies': {components: '1.6.1', base: '1.6.1-' + target}}))
                mobile = web.parent / 'mobile'
                mobile.mkdir()
                (mobile/'package.json').write_text(json.dumps({'devDependencies': {base+'-mobile': '1.6.1-mobile'}}))
                if consumer == 'myscoutee-template':
                    versions = Path(directory)/'server/app/java/gradle/libs.versions.toml'
                    versions.parent.mkdir(parents=True)
                    versions.write_text('base = "1.6.1-java"\n')
                peer = '1.6.2-' + target
                with patch.object(project, 'cmd', return_value=json.dumps({components: peer})) as command:
                    project.consume_upstream()
                    command.assert_any_call('npm', 'view', base+'@1.7.0-'+target, 'peerDependencies', '--json',
                                            cwd=web, capture=True)
                self.assertEqual(json.loads(manifest.read_text())['dependencies'],
                                 {base: '1.7.0-' + target, components: peer})

    def test_components_matrix_notifies_base_before_its_peer_pinned_clients(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                'CI_PROJECT_DIR': directory, 'CI_PROJECT_NAME': 'myscoutee-components', 'LAB_GROUP_PATH': 'lab',
                'LAB_CI_PROVIDER': 'github'}, clear=True):
            root = Path(directory)
            (root/'scripts').mkdir()
            (root/'scripts/pack.mjs').touch()
            (root/'package.json').write_text('{"name":"@fssrepository/myscoutee-components"}')
            project = Project()
            (project.state/'published.json').write_text('{"version":"1.6.2","revision":"tested"}')
            with patch.object(project, 'cmd') as command:
                project.downstream()
                command.assert_called_once()
                self.assertIn('repos/fssrepository/myscoutee-base/dispatches', command.call_args.args)

    def test_angular_dependency_follows_base_release_without_a_template_gitlink(self):
        for name, folder in [('myscoutee-template','frontend/angular'), ('myscoutee-frontend','angular')]:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{
                    'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':name,
                    'LAB_UPSTREAM_PROJECT':'myscoutee-base','LAB_UPSTREAM_VERSION':'1.6.1'},clear=True):
                project=Project()
                manifest=Path(directory)/folder/'package.json'
                manifest.parent.mkdir(parents=True,exist_ok=True)
                package='@fssrepository/myscoutee-base'
                manifest.write_text(json.dumps({'dependencies':{package:'1.6.0-angular'}}))
                mobile=manifest.parent.parent/'mobile/package.json'
                mobile.parent.mkdir()
                mobile.write_text(json.dumps({'devDependencies':{package+'-mobile':'1.6.0-mobile'}}))
                if name=='myscoutee-template':
                    versions=Path(directory)/'server/app/java/gradle/libs.versions.toml'
                    versions.parent.mkdir(parents=True)
                    versions.write_text('base = "1.6.0-java"\n')
                with patch.object(project,'cmd') as command:
                    project.checkout_submodules(project.root,project.spec)
                    command.assert_not_called()
                    project.consume_upstream()
                    self.assertEqual(command.call_count,2)
                    for path in (folder,str(Path(folder).parent/'mobile')):
                        command.assert_any_call('npm','--prefix',path,'install','--package-lock-only','--ignore-scripts','--no-audit','--no-fund')
                self.assertEqual(json.loads(mobile.read_text())['devDependencies'][package+'-mobile'],'1.6.1-mobile')
                self.assertEqual(json.loads(manifest.read_text())['dependencies'][package],'1.6.1-angular')
                if name=='myscoutee-template': self.assertIn('1.6.1-java',versions.read_text())

    def test_application_consumes_the_exact_submodule_commit(self):
        for project, upstream, path, rejected in [
                ('myscoutee','myscoutee-backend','server/app','myscoutee-base'),
                ('myscoutee','myscoutee-frontend','frontend','myscoutee-base')]:
            with self.subTest(project=project), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{
                    'CI_PROJECT_DIR':directory, 'CI_PROJECT_NAME':project,
                    'LAB_SOURCE_BASE':'https://unused.invalid/group','LAB_UPSTREAM_PROJECT':upstream,
                    'LAB_UPSTREAM_VERSION':'1.5.2','LAB_UPSTREAM_REVISION':'a'*40},clear=True):
                candidate=Project()
                (candidate.root/path/'.git').mkdir(parents=True)
                with patch.object(candidate,'cmd') as command:
                    candidate.consume_upstream()
                    command.assert_any_call('git','checkout','--detach','a'*40,cwd=candidate.root/path)
                    os.environ['LAB_UPSTREAM_PROJECT']=rejected
                    with self.assertRaisesRegex(ValueError,'Unexpected upstream'):
                        candidate.consume_upstream()

    @unittest.skipUnless(shutil.which('go'), 'Go module editor required')
    def test_base_snapshot_updates_every_server_manifest_without_builds(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'java/gradle').mkdir(parents=True)
            (root/'rust').mkdir()
            (root/'go').mkdir()
            java=root/'java/gradle/libs.versions.toml'
            rust=root/'rust/Cargo.toml'
            lock=root/'rust/Cargo.lock'
            go=root/'go/go.mod'
            java.write_text('base = "1.6.0-java"\n')
            rust.write_text('myscoutee-base = { path = "../base", version = "=1.6.0-rust" }\n')
            lock.write_text('name = "myscoutee-base"\nversion = "1.6.0-rust"\n')
            go.write_text('module example.test/server\n')
            for version in ('1.8.2-snapshot','1.8.2'):
                bind_server_base(root,version)
                for file,channel in ((java,'java'),(go,'go'),(rust,'rust'),(lock,'rust')):
                    self.assertIn(version+'-'+channel,file.read_text())

    def test_base_snapshot_keeps_the_source_commit_when_packaged(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{
                'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':'myscoutee-base'},clear=True):
            script=Path(directory)/'config/packaging/packages.py'
            script.parent.mkdir(parents=True)
            version='1.8.2-snapshot'
            script.touch()
            candidate=Project()
            candidate.release={'version':version}
            artifact=candidate.dist/'base-go.tar.gz'
            artifact.write_bytes(b'go')
            revision='a'*40
            manifest={'version':version,'revision':revision,'packages':[{
                'target':'go','file':artifact.name,'version':version+'-go','revision':revision,'sha256':digest(artifact)}]}
            (candidate.dist/'base-packages.json').write_text(json.dumps(manifest))
            with patch.object(candidate,'cmd',side_effect=[json.dumps({'version':version,'target':['go']}),revision]), \
                    patch.object(candidate,'snapshot') as commit:
                candidate.package()
                commit.assert_not_called()
            self.assertTrue((candidate.state/'artifact-manifest.json').is_file())
            with self.assertRaisesRegex(ValueError,'Cannot publish'):
                candidate.verify_frontend_release()

    def test_components_snapshot_plans_the_pending_patch(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{
                'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':'myscoutee-components',
                'CI_PIPELINE_ID':'152'},clear=True):
            root=Path(directory)
            (root/'scripts').mkdir()
            (root/'scripts/pack.mjs').touch()
            (root/'package.json').write_text('{"name":"@fssrepository/myscoutee-components","version":"1.6.2-snapshot"}')
            candidate=Project()
            def git(*args): subprocess.run(['git',*args],cwd=root,check=True,capture_output=True)
            git('init','-q')
            git('-c','user.name=Fixture','-c','user.email=fixture@localhost.invalid','commit','--allow-empty','-qm','baseline')
            git('tag','v1.6.1')
            candidate.prepare()
            self.assertEqual(candidate.release['version'],'1.6.2')
            self.assertEqual(json.loads((root/'package.json').read_text())['version'],'1.6.2-snapshot')
            with self.assertRaisesRegex(ValueError,'Cannot publish'):
                candidate.component_archives(published=True)

    def test_template_prepares_selected_snapshot_before_install(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{
                'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':'myscoutee-template',
                'FRONTEND_FRAMEWORK':'react'},clear=True):
            candidate=Project()
            candidate.release={'version':'1.6.2','source':'a'*40}
            lock=Path(directory)/'frontend/react/package-lock.json'
            lock.parent.mkdir(parents=True)
            lock.write_text('{}')
            with patch.object(candidate,'cmd') as command:
                candidate.dependencies()
                first,second=command.call_args_list[:2]
                self.assertEqual((first.args[1].name,first.args[2]),('frontend.py','snapshot'))
                self.assertEqual(second.args[:4],('npm','--prefix','frontend/react','ci'))

    def test_manual_release_rejects_snapshot_and_local_archive_in_web_locks(self):
        for project,dep in (('base','components'),('template','base')):
            with self.subTest(project=project), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{
                    'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':'myscoutee-'+project,
                    'FRONTEND_FRAMEWORK':'react','CI_COMMIT_BRANCH':'master','CI_DEFAULT_BRANCH':'master'},clear=True):
                script=Path(directory)/'config/packaging/packages.py'
                script.parent.mkdir(parents=True)
                script.touch()
                candidate=Project()
                if project=='base': candidate.spec['targets']=['react']
                lock=Path(directory)/'frontend/react/package-lock.json'
                lock.parent.mkdir(parents=True)
                pin={'version':'1.6.2-snapshot-react'}
                data={'packages':{'node_modules/@fssrepository/myscoutee-'+dep:pin}}
                for version,url in [('1.6.2-snapshot-react',''),('1.6.2-react','file:../../build/snapshots/web.tgz')]:
                    pin.update(version=version,resolved=url)
                    lock.write_text(json.dumps(data))
                    with patch.object(candidate,'verify_artifacts'), self.assertRaisesRegex(ValueError,'snapshot'):
                        candidate.release_phase()
                pin.update(resolved='https://registry.example/release.tgz')
                lock.write_text(json.dumps(data))
                candidate.verify_frontend_release()

    def test_prepared_patch_is_not_incremented_twice_before_tagging(self):
        for name in ('myscoutee-template','myscoutee-frontend'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{
                    'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':name,'CI_PIPELINE_ID':'152',
                    'LAB_SOURCE_BASE':'https://unused.invalid/group'},clear=True):
                root=Path(directory)
                if name=='myscoutee-template':
                    (root/'server').mkdir()
                    (root/'server/.env.example').write_text('MYSCOUTEE_VERSION=1.5.2\n')
                    (root/'VERSION').write_text('1.5.2\n')
                else:
                    (root/'angular').mkdir()
                    (root/'angular/package.json').write_text('{"version":"1.5.2"}')
                def git(*args): subprocess.run(['git',*args],cwd=root,check=True,capture_output=True)
                git('init','-q')
                git('-c','user.name=Fixture','-c','user.email=fixture@localhost.invalid','commit','--allow-empty','-qm','baseline')
                git('tag','v1.5.1')
                candidate=Project()
                candidate.prepare()
                self.assertEqual(candidate.release['version'],'1.5.2')
                git('tag','v1.5.2')
                candidate.prepare()
                self.assertEqual(candidate.release['version'],'1.5.3')

    def test_application_patch_initializes_own_versioned_environment(self):
        for name,filename in [('myscoutee','.env'),('myscoutee-template','.env.example')]:
            with self.subTest(project=name), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{
                'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':name,'CI_PIPELINE_ID':'151',
                'LAB_SOURCE_BASE':'https://unused.invalid/group','CI_COMMIT_TITLE':'MSC-129: configuration'},clear=True):
                root=Path(directory); (root/'server').mkdir()
                source=root/'server'/filename
                source.write_text('MYSCOUTEE_VERSION=1.5.0\nPROJECT='+name+'\n')
                (root/'VERSION').write_text('1.5.0\n')
                def git(*args): subprocess.run(['git',*args],cwd=root,check=True,capture_output=True)
                git('init','-q'); git('config','user.name','Fixture'); git('config','user.email','fixture@localhost.invalid')
                git('add','.'); git('commit','-qm','baseline'); git('tag','v1.5.0')
                candidate=Project(); candidate.prepare()
                self.assertEqual(candidate.release['version'],'1.5.1')
                self.assertEqual(candidate.release['delivery'],'partial')
                self.assertEqual(source.read_text(),'MYSCOUTEE_VERSION=1.5.1\nPROJECT='+name+'\n')
                self.assertEqual((root/'server/.env').read_text(),source.read_text())
                self.assertEqual((root/'server/.env.secrets').read_bytes(),b'')

    def test_signing_requires_a_built_deb(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{
            'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':'myscoutee'},clear=True):
            candidate=Project(); candidate.release={'version':'2.0.0','delivery':'deb'}
            policy=candidate.root/'config/packaging/release-project.json'; policy.parent.mkdir(parents=True)
            policy.write_text(json.dumps({'packageName':'myscoutee'}))
            with patch.object(candidate,'deb') as deb, patch.object(candidate,'cmd') as command:
                with self.assertRaisesRegex(ValueError,'manual package:deb'): candidate.sign_deb()
            deb.assert_not_called(); command.assert_not_called()

    def test_application_packages_the_full_base_and_keeps_patches_partial(self):
        for name in ('myscoutee','myscoutee-template'):
            for version,delivery in [('2.0.0','deb'),('1.6.0','deb'),('1.6.1','partial')]:
                with self.subTest(project=name,version=version), tempfile.TemporaryDirectory() as directory, patch.dict(
                        os.environ,{'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':name},clear=True):
                    candidate=Project()
                    candidate.release={'version':version,'delivery':delivery}
                    with patch.object(candidate,'snapshot'), patch.object(candidate,'deb') as deb, patch.object(candidate,'packaging_command') as command:
                        candidate.package()
                    if delivery=='deb':
                        deb.assert_called_once_with()
                        command.assert_not_called()
                    else:
                        command.assert_called_once_with('client-tools')
                        deb.assert_not_called()

    @unittest.skipUnless(shutil.which('git'), 'Git archive integration runs on the native group runner')
    def test_source_archive_contains_candidate_version_not_old_head(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':'myscoutee-skills','CI_PIPELINE_ID':'71','CI_COMMIT_TITLE':'release: minor'},clear=True):
            root=Path(directory)
            def git(*args): return subprocess.run(['git',*args],cwd=root,check=True,capture_output=True,text=True)
            git('init','-q'); git('config','user.name','Fixture'); git('config','user.email','fixture@localhost.invalid')
            # Runner initializes with an empty Git template (no info directory).
            shutil.rmtree(root/'.git/info',ignore_errors=True)
            (root/'VERSION').write_text('1.2.3\n'); git('add','VERSION'); git('commit','-qm','baseline')
            Project().prepare()
            candidate=Project()
            with patch.object(candidate, 'upload', side_effect=AssertionError('Candidate upload')):
                candidate.package()
            import tarfile
            with tarfile.open(candidate.dist/'myscoutee-skills-1.3.0.tar.gz') as archive:
                self.assertEqual(archive.extractfile('myscoutee-skills-1.3.0/VERSION').read(),b'1.3.0\n')
            candidate.verify_artifacts()
            next(candidate.dist.iterdir()).write_text('tampered')
            with self.assertRaises(ValueError): candidate.verify_artifacts()

    @unittest.skipUnless(shutil.which('git'), 'Native Git snapshot integration')
    def test_frontend_snapshot_excludes_generated_docs_and_private_configuration(self):
        for name in ('myscoutee-frontend',):
            with self.subTest(project=name), tempfile.TemporaryDirectory() as directory, \
                    patch.dict(os.environ, {'CI_PROJECT_DIR': directory, 'CI_PROJECT_NAME': name}, clear=True):
                root = Path(directory)
                def git(*args):
                    return subprocess.check_output(['git', *args], cwd=root, text=True).strip()
                git('init', '-q'); git('config', 'user.name', 'Fixture')
                git('config', 'user.email', 'fixture@localhost.invalid')
                (root / '.gitignore').write_text('/.lab/\n/docs/\n')
                (root / 'docs').mkdir()
                (root / 'source.txt').write_text('old source')
                git('add', '.'); git('commit', '-qm', 'baseline')
                (root / 'source.txt').write_text('new source')
                (root / 'docs/new.js').write_text('new build')
                (root / 'docs/keys').mkdir()
                (root / 'docs/keys/private.json').write_text('private fixture')
                candidate = Project(); candidate.release = {'version': '1.5.1'}
                candidate.snapshot()
                self.assertEqual(git('show', 'HEAD:source.txt'), 'new source')
                tracked = git('ls-tree', '-r', '--name-only', 'HEAD').splitlines()
                self.assertNotIn('docs/new.js', tracked)
                self.assertNotIn('docs/keys/private.json', tracked)
                self.assertFalse(any(p.startswith('.lab/') for p in tracked))

    def test_base_cannot_be_forced_through_partial_deploy(self):
        for name in ('myscoutee','myscoutee-template'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory, patch.dict(
                    os.environ,{'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':name,
                                'LAB_DEPLOY_FORMAT':'partial','LAB_TARGET':'netcup'},clear=True):
                candidate=Project()
                candidate.release={'version':'1.6.0','delivery':'deb'}
                with patch.object(candidate,'cmd') as command, self.assertRaisesRegex(ValueError,'full DEB'):
                    candidate.deploy()
                command.assert_not_called()

    def test_partial_deb_captures_only_the_selected_services_for_both_products(self):
        for name in ('myscoutee','myscoutee-template'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory, patch.dict(
                    os.environ,{'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':name,'LAB_PARTIAL_SERVICES':'server,nginx'},clear=True):
                project=Project()
                project.release={'version':'1.6.2','delivery':'partial'}
                policy=project.root/'config/packaging/release-project.json'
                policy.parent.mkdir(parents=True)
                policy.write_text(json.dumps({'packageName':name,'images':[
                    {'service':s,'repository':name+'-'+s,'tagSuffix':'prod'} for s in ('nginx','server','minio')]}))
                file=project.dist/f'{name}_1.6.2-go_amd64.deb'
                checked=[]
                def execute(*args,**kwargs):
                    if args[:2]==('docker','compose'): return '{"services":{}}'
                    if args[:3]==('docker','image','inspect'): return 'sha256:'+'a'*64
                    if args[:2]==('openssl','req'): return
                    if args[:2]==('docker','run'):
                        self.assertIn('NGINX_CONFIG_TEST_ONLY=true',args)
                        self.assertEqual(args[args.index('--network')+1],'none')
                        checked.append(args[-1])
                        return
                    self.assertEqual(args[-1], 'build-debian-release')
                    self.assertEqual(kwargs['env']['MYSCOUTEE_PARTIAL_SERVICES'],'server,nginx')
                    file.write_bytes(b'package')
                    file.with_suffix('.deb.sha256').write_text(f'{digest(file)}  {file.name}\n')
                with patch.object(project,'cmd',side_effect=execute), patch.object(project,'server_suffix',return_value='-go'):
                    project.capture_application_images()
                    self.assertEqual(checked,['sha256:'+'a'*64])
                    self.assertEqual([x['service'] for x in json.loads((project.state/'images.json').read_text())],['nginx','server'])
                    project.record_artifacts()
                    project.deb()
                    self.assertEqual(project.github_release_assets(),[file,file.with_suffix('.deb.sha256')])

    def test_application_deb_uses_existing_images_and_checks_the_selected_file(self):
        for name,package in [('myscoutee','myscoutee'),('myscoutee-template','myscoutee-template')]:
            for language in ('go','rust','java'):
                with self.subTest(project=name,language=language), tempfile.TemporaryDirectory() as directory, patch.dict(
                        os.environ,{'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':name},clear=True):
                    candidate=Project()
                    candidate.plan_file.write_text(json.dumps({'version':'1.7.0','delivery':'deb'}))
                    os.environ['MYSCOUTEE_COMPATIBLE_PACKAGE_VERSIONS']='1.5.0'
                    candidate=Project()
                    self.assertEqual(os.environ['MYSCOUTEE_COMPATIBLE_PACKAGE_VERSIONS'],'1.7.0')
                    policy=candidate.root/'config/packaging/release-project.json'
                    policy.parent.mkdir(parents=True)
                    policy.write_text(json.dumps({'packageName':package}))
                    file=candidate.dist/f'{package}_1.7.0-{language}_amd64.deb'
                    checksum=file.with_suffix('.deb.sha256')
                    def build(*args,env):
                        self.assertEqual(args,('npm','--prefix','config/packaging','run','release','--','build-debian-release'))
                        self.assertEqual(env['BUILD_ARTIFACTS'],'false')
                        file.write_bytes(b'package')
                        checksum.write_text(f'{digest(file)}  {file.name}\n')
                    with patch.object(candidate,'snapshot'), patch.object(candidate,'server_suffix',return_value='-'+language), \
                            patch.object(candidate,'cmd',side_effect=build) as command:
                        candidate.package()
                        self.assertEqual(candidate.github_release_assets(),[file,checksum])
                        candidate.deb()
                        command.assert_called_once()
                        checksum.write_text(f'{digest(file)}  another.deb\n')
                        candidate.record_artifacts()
                        with self.assertRaisesRegex(ValueError,'checksum'):
                            candidate.deb()

    def test_unpublished_vmware_candidate_deploys_without_release(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':'myscoutee-template','LAB_TARGET':'vmware','LAB_DEPLOY_FORMAT':'deb'},clear=True):
            candidate=Project(); candidate.release={'version':'2.0.0','delivery':'deb'}
            with patch.object(candidate,'verify_artifacts'), patch.object(candidate,'sign_deb') as sign, patch.object(candidate,'cmd') as command:
                candidate.deploy()
            sign.assert_called_once(); self.assertEqual(command.call_args.args[0],'bash')
            self.assertFalse((candidate.state/'published.json').exists())

    def test_partial_uses_product_service_mapping_and_existing_image_id(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':'myscoutee','LAB_TARGET':'vmware','LAB_DEPLOY_FORMAT':'partial','LAB_PARTIAL_SERVICES':'registry'},clear=True):
            candidate=Project(); candidate.release={'version':'1.5.1','delivery':'partial'}
            policy=candidate.root/'config/packaging/release-project.json'; policy.parent.mkdir(parents=True)
            policy.write_text(json.dumps({'clientTools':{'services':[{'name':'registry','imageService':'registry-demo'},
                {'name':'mongodb','container':'mongodb','environment':'MONGO_IMAGE','sameUpstream':True}]}}))
            (candidate.state/'images.json').write_text(json.dumps([{'service':'registry-demo','imageId':'sha256:abc','reference':'old'}]))
            with patch.object(candidate,'verify_artifacts'), patch.object(candidate,'seal_partial'), patch.object(candidate,'cmd') as command:
                candidate.deploy()
            self.assertEqual(command.call_args_list[0].args[-1],'old')
            self.assertEqual(json.loads((candidate.dist/'partial-images.json').read_text())['images'][0]['service'],'registry')

    def test_kvm_server_language_keeps_other_locks_intact(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{
                'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':'myscoutee-template',
                'LAB_KVM_STATE_ROOT':directory+'/.local/state'},clear=True):
            candidate=Project()
            runtime=candidate.root/'config/microservices/deploy/runtime.json'
            runtime.parent.mkdir(parents=True)
            runtime.write_text('original')
            (candidate.state/'kvm-runtime.json').write_text('private')
            (candidate.dist/'kvm-images.lock.json').write_text('candidate')
            for language in ('java','go','rust'):
                filename='images.lock.json' if language=='java' else f'images.{language}.lock.json'
                lock=runtime.with_name(filename)
                lock.write_text(language)
                with patch.dict(os.environ,SERVER_LANGUAGE=language), candidate.kvm_runtime():
                    self.assertEqual(lock.read_text(),'candidate')
                self.assertEqual(lock.read_text(),language)
            with patch.dict(os.environ,SERVER_LANGUAGE='../invalid'), self.assertRaises(ValueError):
                candidate.kvm_lock()

    def test_kvm_private_configuration_is_restored_after_failure(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{'CI_PROJECT_DIR':directory,'CI_PROJECT_NAME':'myscoutee-template','LAB_KVM_STATE_ROOT':directory+'/.local/state'},clear=True):
            candidate=Project(); candidate.release={'version':'2.0.0'}
            runtime=candidate.root/'config/microservices/deploy/runtime.json'; runtime.parent.mkdir(parents=True)
            runtime.write_text('original'); runtime.with_name('images.lock.json').write_text('original lock')
            (candidate.state/'kvm-runtime.json').write_text('private')
            (candidate.dist/'kvm-images.lock.json').write_text('new lock')
            with self.assertRaises(RuntimeError):
                with candidate.kvm_runtime():
                    self.assertEqual(runtime.read_text(),'private'); raise RuntimeError('fixture failure')
            self.assertEqual(runtime.read_text(),'original')
            self.assertEqual(runtime.with_name('images.lock.json').read_text(),'original lock')


class NetcupDeploymentTests(unittest.TestCase):
    def test_local_application_state_and_runner_state_resolve_the_same_checkout(self):
        helper=Path(__file__).resolve().parents[1]/'scripts/remote.sh'
        for name in ('myscoutee','myscoutee-template'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory, patch.dict(
                    os.environ,{'CI_PROJECT_NAME':name},clear=True), patch.object(Path,'cwd',return_value=Path(directory)):
                root=Path(directory).resolve()
                local=Project()
                self.assertEqual(local.state,root/'.local/deploy/lab')
                self.assertFalse((root/'.lab').exists())
                os.environ['CI_PROJECT_DIR']=directory
                self.assertEqual(Project().state,local.state)
                for runner in ({'GITHUB_ACTIONS':'true'},{'GITLAB_CI':'true'}):
                    with patch.dict(os.environ,runner):
                        self.assertEqual(Project().state,root/'.lab')
                for path in (local.state,root/'.local/deploy/msc143-deploy-1234',root/'.lab'):
                    resolved=subprocess.check_output(['bash','-ec','source "$1"; candidate_project_root "$2"',
                                                      '_',helper,path],text=True).strip()
                    self.assertEqual(Path(resolved),root)

    def test_partial_uses_published_digests_without_local_docker(self):
        for name in ('myscoutee', 'myscoutee-template'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory, patch.dict(
                    os.environ, {'CI_PROJECT_DIR':directory, 'CI_PROJECT_NAME':name,
                                 'LAB_TARGET':'netcup', 'LAB_PARTIAL_SERVICES':'nginx',
                                 'GITHUB_REPOSITORY_OWNER':'example','CI_PIPELINE_ID':'12'},clear=True):
                project=Project()
                project.release={'version':'1.6.2','delivery':'partial'}
                project.plan_file.write_text(json.dumps(project.release))
                with self.assertRaisesRegex(ValueError,'Publish this candidate'):
                    project.deploy()
                (project.state/'published.json').write_text(json.dumps({'version':'1.6.2'}))
                package = name
                config=project.root/'config/packaging'
                config.mkdir(parents=True)
                policy={'packageName':package,
                        'clientTools':{'services':[{'name':'nginx','imageService':'web'}],
                                       'stateDirectory':'/var/lib/'+package,'serverDirectory':'/opt/'+package+'/server'},
                        'images':[{'service':'web','repository':package+'-nginx','tagSuffix':'prod'}]}
                (config/'release-project.json').write_text(json.dumps(policy))
                lib=project.packaging/'release/lib'
                lib.mkdir(parents=True)
                (lib/'release-config.sh').write_text('release_backend_language() { echo "${SERVER_LANGUAGE:-go}"; }\n')
                (lib/'release-project.sh').write_text("""
release_project_suffix() { printf -- "-%s" "$RELEASE_PROJECT_LANGUAGE"; }
release_project_parse_deb() {
  [[ "$1" == 1.5.0 || "$1" == *-go || "$1" == *-java || "$1" == *-rust ]] || return 1
  RELEASE_PRODUCT_VERSION="${1%-*}"
}
""")
                tools=project.packaging/'client-tools'
                tools.mkdir(parents=True)
                (tools/'client-project.sh').write_text("""
release_project_client_service() { echo "$1"; }
release_project_patch_probe() {
  echo 'echo "check $*" >> calls
  [[ "$1" == 1.6.2 && "$2" == 1.5.0 && "$3" == nginx && "${APPLIED_PATCH:-}" == yes ]]'
}
""")
                (tools/'remote-transport.sh').write_text("""
remote_transport_setup() { :; }
remote_transport_cleanup() { :; }
remote_transport_scp() { echo "scp $*" >> calls; }
remote_transport_run() { echo "run $*" >> calls; }
remote_transport_run_root() {
  if [[ "$1" == bash && "$2" == -ec ]]; then "$@"; return; fi
  echo "root $*" >> calls
  if [[ "$1" == dpkg-query ]]; then
    [[ "$3" == '-f=${db:Status-Status} ${Version}' ]] || return 1
    echo "${STATUS:-installed} ${INSTALLED:-1.6.0-go}"
  fi
}
""")
                install=project.state/'install.env'
                install.write_text('REMOTE_HOST_KEY_CHECKING=yes\n')
                private=project.state/'key'
                public=project.state/'public'
                subprocess.run(['openssl','genpkey','-algorithm','Ed25519','-out',private],check=True)
                subprocess.run(['openssl','pkey','-in',private,'-pubout','-out',public],check=True)
                der=subprocess.check_output(['openssl','pkey','-in',private,'-pubout','-outform','DER'])
                os.environ.update(LAB_INSTALL_CONFIG=str(install),LAB_SIGNING_KEY=str(private),
                    LAB_TRUSTED_PUBLIC_KEY=str(public),
                    LAB_TRUSTED_KEY_FINGERPRINT='sha256:'+hashlib.sha256(der).hexdigest())
                (project.dist/(package+'-client-tools_1.6.2.tar.gz')).write_bytes(b'tools')
                (project.dist/'partial-data.tar.gz').write_bytes(b'migration data')
                source='ghcr.io/example/'+package+'-nginx'
                pinned=source+'@sha256:'+'f'*64
                item={'service':'web','reference':source+':1.6.2-prod','digest':pinned}
                inventory=project.dist/'published-images.json'
                calls=project.root/'calls'
                for ref in (source+':latest',pinned.replace('example/','elsewhere/'),pinned):
                    item['digest']=ref
                    inventory.write_text(json.dumps({'version':'1.6.2','images':[item]}))
                    project.seal_partial()
                    if ref!=pinned:
                        with self.assertRaises(subprocess.CalledProcessError):project.deploy()
                        self.assertFalse(calls.exists())
                del os.environ['LAB_SIGNING_KEY']
                with patch.dict(os.environ,{'STATUS':'not-installed'}):
                    with self.assertRaises(subprocess.CalledProcessError):project.deploy()
                    self.assertNotIn('backup-production.sh',calls.read_text())
                calls.unlink()
                for installed in ('1.5.0','1.6.0-bad','1.6.0','1.7.0-go'):
                    with patch.dict(os.environ,{'INSTALLED':installed,'LAB_PARTIAL_DATA':'true'}):
                        with self.assertRaises(subprocess.CalledProcessError):project.deploy()
                        self.assertNotIn('backup-production.sh',calls.read_text())
                        self.assertNotIn('stop ',calls.read_text())
                        self.assertNotIn('scp ',calls.read_text())
                    calls.unlink()
                with patch.dict(os.environ,{'INSTALLED':'1.5.0','APPLIED_PATCH':'yes'}):
                    project.deploy()
                log=calls.read_text()
                check=f'check 1.6.2 1.5.0 nginx /var/lib/{package} /opt/{package}/server'
                self.assertLess(log.index(check),log.index('backup-production.sh'))
                self.assertIn('install-temporary-image.sh install nginx '+pinned,log)
                calls.unlink()
                for installed,language in [('1.6.0-rust','go'),('1.6.0-go','rust'),('1.6.0-java','go')]:
                    with patch.dict(os.environ,{'SERVER_LANGUAGE':language,'INSTALLED':installed}):
                        project.deploy()
                    calls.unlink()
                project.deploy()
                self.assertIn('install-temporary-image.sh install nginx '+pinned,calls.read_text())
                self.assertNotIn('partial-images.tar',calls.read_text())
                self.assertNotIn('docker load',calls.read_text())
                calls.unlink()
                inventory.write_text('{}')
                project.record_artifacts()
                with self.assertRaises(subprocess.CalledProcessError):project.deploy()
                self.assertFalse(calls.exists())


if __name__=='__main__': unittest.main()
