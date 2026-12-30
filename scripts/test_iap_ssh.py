import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from scripts import iap_ssh


class IapSshTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.rt = self.root / 'rt'
        self.rt.mkdir(mode=0o700)
        self.enterContext(mock.patch.dict(os.environ, {'SDOW_IAP_SSH_DIR': str(self.rt)}))
        self.spec = {
            'project': 'example-proj',
            'zone': 'us-central1-c',
            'instance': 'example-api',
            'id': '123456789',
            'user': 'operator',
            'key': str(self.root / 'key'),
            'hosts': str(self.root / 'known_hosts'),
        }

    def test_validate_spec_rejects_invalid_inputs(self):
        iap_ssh.validate_spec(self.spec)
        for field, bad in (
            ('project', 'BAD_PROJ'),
            ('zone', '../zone'),
            ('instance', 'vm;rm'),
            ('user', 'root@host'),
            ('id', 'not-numeric'),
            ('host_key_alias', 'bad alias'),
        ):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    iap_ssh.validate_spec(dict(self.spec, **{field: bad}))

    def test_runtime_dir_rejects_symlink_and_enforces_0700(self):
        link = self.root / 'symlink-rt'
        link.symlink_to(self.rt)
        with mock.patch.dict(os.environ, {'SDOW_IAP_SSH_DIR': str(link)}):
            with self.assertRaises(iap_ssh.TunnelError):
                iap_ssh.runtime_dir()

        loose = self.root / 'loose-rt'
        loose.mkdir(mode=0o755)
        with mock.patch.dict(os.environ, {'SDOW_IAP_SSH_DIR': str(loose)}):
            resolved = iap_ssh.runtime_dir()
        self.assertEqual(stat.S_IMODE(resolved.stat().st_mode), 0o700)

    def test_session_key_is_short_and_sensitive_to_target_identity(self):
        k1 = iap_ssh.session_key(self.spec)
        self.assertEqual(len(k1), 16)
        self.assertNotEqual(k1, iap_ssh.session_key(dict(self.spec, instance='other-api')))
        self.assertNotEqual(k1, iap_ssh.session_key(dict(self.spec, key=str(self.root / 'other-key'))))
        self.assertNotEqual(k1, iap_ssh.session_key(dict(self.spec, hosts=str(self.root / 'other-hosts'))))
        self.assertNotEqual(k1, iap_ssh.session_key(dict(self.spec, id='999')))

    def test_build_ssh_command_preserves_strict_host_checking_and_multiplexing(self):
        sock = self.rt / 'abc.sock'
        argv = iap_ssh.build_ssh_command(self.spec, 22222, sock, 'hostname', persist=900)
        self.assertEqual(argv[0], 'ssh')
        self.assertIn('-T', argv)
        self.assertIn('22222', argv)
        self.assertIn('BatchMode=yes', argv)
        self.assertIn('StrictHostKeyChecking=yes', argv)
        self.assertIn('UserKnownHostsFile=' + self.spec['hosts'], argv)
        self.assertIn('ControlPath=' + str(sock), argv)
        self.assertIn('ControlMaster=auto', argv)
        self.assertIn('ControlPersist=900', argv)
        self.assertIn('HostKeyAlias=compute.123456789', argv)
        self.assertIn('IdentitiesOnly=yes', argv)
        self.assertEqual(argv[-2:], ['operator@127.0.0.1', 'hostname'])

    def test_start_reuse_active_and_stop_session(self):
        fake_proc = mock.Mock(pid=43210)
        fake_proc.poll.return_value = None
        ok = subprocess.CompletedProcess([], 0, b'', b'')

        with mock.patch.object(iap_ssh, '_allocate_port', return_value=23456), \
                mock.patch.object(iap_ssh.subprocess, 'Popen', return_value=fake_proc) as popen, \
                mock.patch.object(iap_ssh, '_port_open', return_value=True), \
                mock.patch.object(iap_ssh, '_pid_alive', return_value=True), \
                mock.patch.object(iap_ssh.subprocess, 'run', return_value=ok) as run:
            state = iap_ssh.start_session(self.spec, persist=300)
            self.assertEqual(state['pid'], 43210)
            self.assertEqual(state['port'], 23456)
            popen.assert_called_once()
            tunnel_argv = popen.call_args.args[0]
            self.assertEqual(tunnel_argv[:4], ['gcloud', 'compute', 'start-iap-tunnel', 'example-api'])
            self.assertIn('--local-host-port=127.0.0.1:23456', tunnel_argv)
            # Warmup handshake ran over multiplexed ssh
            self.assertEqual(run.call_args.args[0][0], 'ssh')
            self.assertEqual(run.call_args.args[0][-1], 'true')

            # State file is private 0600
            s_path = iap_ssh.state_path(state['key_id'], self.rt)
            self.assertEqual(stat.S_IMODE(s_path.stat().st_mode), 0o600)

            # Second start reuses existing session without spawning a new tunnel
            reused = iap_ssh.start_session(self.spec)
            self.assertEqual(reused['pid'], 43210)
            popen.assert_called_once()

            # active_ssh_command returns multiplexed ssh argv for matching target
            cmd = iap_ssh.active_ssh_command(self.spec, 'echo hi')
            self.assertIsNotNone(cmd)
            self.assertEqual(cmd[0], 'ssh')
            self.assertIn('23456', cmd)
            self.assertEqual(cmd[-1], 'echo hi')

            # Different target does not reuse this session
            self.assertIsNone(iap_ssh.active_ssh_command(dict(self.spec, instance='other-vm'), 'echo hi'))

            # Stop closes control master, terminates tunnel PID, removes state
            Path(state['socket']).touch()
            with mock.patch.object(iap_ssh, '_terminate_pid') as term:
                self.assertTrue(iap_ssh.stop_session(self.spec))
                term.assert_called_once_with(43210)
            self.assertFalse(s_path.exists())
            self.assertFalse(Path(state['socket']).exists())

    def test_start_cleans_up_tunnel_if_handshake_fails(self):
        fake_proc = mock.Mock(pid=54321)
        fake_proc.poll.return_value = None
        fail = subprocess.CompletedProcess([], 255, b'', b'bad host key')

        with mock.patch.object(iap_ssh, '_allocate_port', return_value=24567), \
                mock.patch.object(iap_ssh.subprocess, 'Popen', return_value=fake_proc), \
                mock.patch.object(iap_ssh, '_port_open', return_value=True), \
                mock.patch.object(iap_ssh.subprocess, 'run', return_value=fail), \
                mock.patch.object(iap_ssh, '_terminate_pid') as term:
            with self.assertRaisesRegex(iap_ssh.TunnelError, 'exit 255'):
                iap_ssh.start_session(self.spec)
            term.assert_called_once_with(54321)
        self.assertIsNone(iap_ssh.active_session(self.spec))

    def test_cli_run_and_status_with_target_file(self):
        target_file = self.root / 'target.json'
        target_file.write_text(json.dumps(self.spec))
        state = {
            'key_id': iap_ssh.session_key(self.spec),
            'pid': 77777,
            'port': 25678,
            'socket': str(self.rt / 'test.sock'),
            'persist': 600,
            'project': self.spec['project'],
            'zone': self.spec['zone'],
            'instance': self.spec['instance'],
            'user': self.spec['user'],
        }
        with mock.patch.object(iap_ssh, 'active_session', return_value=state), \
                mock.patch.object(iap_ssh.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as run:
            rc = iap_ssh.main(['run', '--target', str(target_file), '--', 'uptime'])
        self.assertEqual(rc, 0)
        self.assertEqual(run.call_args.args[0][0], 'ssh')
        self.assertEqual(run.call_args.args[0][-1], 'uptime')

    def test_stop_all_cleans_up_multiple_sessions(self):
        for idx, name in enumerate(('vm-a', 'vm-b')):
            spec = dict(self.spec, instance=name)
            key = iap_ssh.session_key(spec)
            sock = iap_ssh.socket_path(key, self.rt)
            sock.touch()
            iap_ssh._write_state(iap_ssh.state_path(key, self.rt), {
                'key_id': key,
                'pid': 60000 + idx,
                'port': 26000 + idx,
                'socket': str(sock),
                'user': 'operator',
            })
        with mock.patch.object(iap_ssh, '_terminate_pid') as term, \
                mock.patch.object(iap_ssh.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)):
            stopped = iap_ssh.stop_all_sessions(base=self.rt)
        self.assertEqual(stopped, 2)
        self.assertEqual(term.call_count, 2)
        self.assertEqual(list(self.rt.glob('*.json')), [])
        self.assertEqual(list(self.rt.glob('*.sock')), [])


if __name__ == '__main__':
    unittest.main()
