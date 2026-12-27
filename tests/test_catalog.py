import runpy
import sys
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from catalog import read_catalog, order, consumers


class CatalogTests(unittest.TestCase):
    def test_shared_build_selects_only_the_union_of_application_targets(self):
        projects=read_catalog()
        selected=[]
        for name in ('myscoutee','myscoutee-template'):
            matrix=projects[name]['matrix']
            selected.extend([matrix['server'],matrix['frontend'],*matrix['mobile']])
        self.assertEqual(projects['myscoutee-base']['targets'],list(dict.fromkeys(selected)))
        for owner in ('myscoutee-frontend','myscoutee-backend'):
            self.assertEqual(projects[owner]['matrix'],projects['myscoutee']['matrix'])

    def test_all_projects_have_acyclic_release_dependencies(self):
        projects = read_catalog()
        result = order(projects)
        self.assertEqual(len(result), len(projects))
        for name, item in projects.items():
            for dependency in item['depends_on']:
                self.assertLess(result.index(dependency), result.index(name))

    def test_template_never_inherits_backend_only_services(self):
        projects = read_catalog()
        chain = order(projects, ['myscoutee-template'])
        self.assertNotIn('server', projects['myscoutee-template'])
        self.assertIn('myscoutee-template', consumers(projects, 'myscoutee-base'))
        self.assertNotIn('frontend',projects['myscoutee-template'])
        self.assertNotIn('myscoutee-template-frontend', projects)
        self.assertIn('myscoutee-components', chain)
        self.assertIn('myscoutee-frontend',consumers(projects,'myscoutee-base'))
        self.assertNotIn('myscoutee', chain)
        self.assertNotIn('myscoutee-payment-simulator', chain)
        self.assertNotIn('myscoutee-registry', chain)

    def test_mobile_build_input_is_only_generated_for_netcup_deployments(self):
        script = Path(__file__).resolve().parents[1]/'scripts/install-project-ci.py'
        files = runpy.run_path(str(script))['files']
        for name, spec in read_catalog().items():
            with self.subTest(project=name):
                actions = files(name, spec)['github-actions.yml']
                expected = 1 if 'netcup' in spec.get('deploy', []) else 0
                self.assertEqual(actions.count('      mobile_builds:\n'), expected)
                self.assertEqual(actions.count('LAB_MOBILE_BUILDS: ${{ inputs.mobile_builds }}'), expected)
                self.assertIn('      candidate:\n', actions)

    def test_fixture_relationship_is_not_a_release_cycle(self):
        data = read_catalog()
        self.assertIn('myscoutee', data['myscoutee-packaging']['fixtures'])
        self.assertLess(order(data).index('myscoutee-packaging'), order(data).index('myscoutee'))

    def test_components_release_triggers_both_frontends(self):
        self.assertEqual(consumers(read_catalog(),'myscoutee-components'), ['myscoutee-base','myscoutee-frontend','myscoutee-template'])

    def test_cycles_and_unknown_dependencies_fail(self):
        with self.assertRaises(ValueError):
            order({'a':{'type':'npm','depends_on':['a']}})
        with self.assertRaises(ValueError):
            order({'a':{'type':'npm','depends_on':['b']}})
