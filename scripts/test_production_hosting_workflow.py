"""Verify the actual production workflow prepares only a safe Hosting deployment."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github/workflows/firebase-hosting-merge.yml'


class ProductionHostingWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runner = self.root / 'runner'
        self.site = self.runner / 'sdow-production/site'
        self.site.mkdir(parents=True)
        (self.site / 'index.html').write_text('<html></html>')
        self.config = json.loads((ROOT / 'firebase.json').read_text())
        self.write_config()
        workflow = WORKFLOW.read_text()
        section = workflow.split('      - name: Validate assets and prepare Hosting configuration\n', 1)[1]
        section = section.split('        run: |\n', 1)[1].split('      - name: Authenticate to production\n', 1)[0]
        self.command = textwrap.dedent(section)

    def write_config(self):
        (self.root / 'firebase.json').write_text(json.dumps(self.config))

    def run_prepare(self):
        env = {**os.environ, 'RUNNER_TEMP': str(self.runner)}
        return subprocess.run(['bash', '-e', '-c', self.command], cwd=self.root, env=env,
                              capture_output=True, text=True)

    def test_uses_only_production_site_and_preserves_hosting_rules(self):
        result = self.run_prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        config = json.loads((self.runner / 'sdow-production/firebase.json').read_text())
        self.assertEqual(config['hosting']['site'], 'sdow-prod')
        self.assertEqual(config['hosting']['public'], 'site')
        self.assertEqual(config['hosting']['headers'], self.config['hosting']['headers'])
        self.assertEqual(config['hosting']['rewrites'], self.config['hosting']['rewrites'])

    def test_rejects_hooks_and_symlinks(self):
        self.config['hosting']['predeploy'] = ['untrusted-command']
        self.write_config()
        self.assertNotEqual(self.run_prepare().returncode, 0)
        self.config['hosting'].pop('predeploy')
        self.write_config()
        (self.site / 'link').symlink_to(self.root / 'firebase.json')
        self.assertNotEqual(self.run_prepare().returncode, 0)


if __name__ == '__main__':
    unittest.main()
