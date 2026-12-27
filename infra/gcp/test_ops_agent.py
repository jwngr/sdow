import os
import subprocess
import tempfile
import unittest
from pathlib import Path


class OpsAgentInstallTest(unittest.TestCase):
    def test_unattended_install_preserves_preexisting_configuration(self):
        root = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            (tmp / 'dpkg-query').write_text('#!/bin/sh\nexit 1\n')
            (tmp / 'systemctl').write_text('#!/bin/sh\nprintf "%s\\n" "$*" > "$CHECK_DIR/systemctl"\n')
            installer = tmp / 'repo-installer'
            installer.write_text('''#!/bin/bash
set -e
test "$DEBIAN_FRONTEND" = noninteractive
grep -q -- --force-confold "$APT_CONFIG"
printf '%s\\n' "$*" > "$CHECK_DIR/installer"
''')
            for path in (tmp / 'dpkg-query', tmp / 'systemctl', installer):
                path.chmod(0o755)
            setup = (root / 'install-ops-agent.sh').read_text().replace(
                '/usr/local/lib/sdow/google-ops-agent-repo.sh', str(installer))
            script = tmp / 'setup.sh'
            script.write_text(setup)
            env = dict(os.environ, PATH=str(tmp) + os.pathsep + os.environ['PATH'], CHECK_DIR=str(tmp))
            subprocess.run(['bash', str(script)], env=env, check=True)
            self.assertEqual((tmp / 'installer').read_text().strip(), '--also-install --version=2.*.*')
            self.assertEqual((tmp / 'systemctl').read_text().strip(), 'enable --now google-cloud-ops-agent.service')


if __name__ == '__main__':
    unittest.main()
