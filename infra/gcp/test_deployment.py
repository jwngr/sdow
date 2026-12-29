"""Exercise deployment configuration and certificate lifecycle without root."""
import concurrent.futures
import http.client
import http.server
import json
import os
import re
import socket
import ssl
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GCP = ROOT / 'infra/gcp'


def supports_http2_directive():
    nginx = shutil.which('nginx')
    if not nginx:
        return False
    version = subprocess.run([nginx, '-v'], capture_output=True, text=True)
    match = re.search(r'nginx/(\d+)\.(\d+)\.(\d+)', version.stderr)
    return bool(match and tuple(map(int, match.groups())) >= (1, 25, 1))


class DeploymentTest(unittest.TestCase):
    def test_bootstrap_requires_packaged_worker_and_restricts_api_writes(self):
        startup = (GCP / 'startup.sh.tftpl').read_text()
        self.assertNotRegex(startup, r'\b(rustc|gcc)\b')
        self.assertNotIn('ACL_MODE', startup)
        self.assertLess(startup.index('tar -xzf'), startup.index('test -x /opt/sdow/rust-search'))
        self.assertLess(startup.index('test -x /opt/sdow/rust-search'), startup.index('.ready.partial'))
        service = startup.split('sdow-trial.service <<', 1)[1].split('[Install]', 1)[0]
        for setting in ('NoNewPrivileges=true', 'PrivateTmp=true', 'ProtectHome=true',
                        'ProtectSystem=strict', 'ReadWritePaths=/var/lib/sdow'):
            self.assertIn(setting, service.splitlines())

    def test_candidate_does_not_enable_backup_timer(self):
        startup = (GCP / 'startup.sh.tftpl').read_text()
        self.assertIn('systemctl enable --now sdow-health.timer', startup)
        self.assertNotIn('systemctl enable --now sdow-backup.timer', startup)
        self.assertIn('Unit=sdow-scheduled-backup.service', startup)
        self.assertIn('OnCalendar=*-*-* 09:00:00 UTC', startup)
        self.assertIn('RandomizedDelaySec=10m', startup)
        self.assertIn('/opt/sdow/deploy/scheduled_backup.py', startup)
        instructions = (ROOT / 'docs/deploying-a-new-server.md').read_text()
        self.assertIn('sudo systemctl enable --now sdow-backup.timer', instructions)
        self.assertGreater(instructions.index('sudo systemctl enable --now sdow-backup.timer'),
                           instructions.index('## Transfer history and switch traffic'))

    def test_tls_config_limits_only_search_and_has_security_headers(self):
        conf = (GCP / 'nginx-https.conf').read_text()
        self.assertIn('map $request_method $sdow_client { default ""; POST $binary_remote_addr; }',
                      ' '.join(conf.split()))
        self.assertIn('limit_req_zone $sdow_client zone=sdow_search:1m rate=1r/s;', conf)
        self.assertIn('POST $server_name;', conf)
        self.assertIn('http2 on;', conf)
        self.assertIn('X-Content-Type-Options "nosniff" always', conf)
        paths = conf.split('location = /paths {', 1)[1].split('}', 1)[0]
        health = conf.split('location = /ok {', 1)[1].split('}', 1)[0]
        self.assertIn('limit_req zone=sdow_search', paths)
        self.assertIn('limit_req_status 429', paths)
        self.assertIn('client_max_body_size 4k;', paths)
        self.assertIn('limit_conn sdow_active 2;', paths)
        self.assertIn('limit_conn_status 503;', paths)
        self.assertIn('error_page 502 = @search_bad_gateway;', paths)
        self.assertIn('error_page 504 = @search_timeout;', paths)
        details = conf.split('location = /details {', 1)[1].split('}', 1)[0]
        self.assertIn('client_max_body_size 4k;', details)
        self.assertIn('limit_req zone=sdow_details burst=2 nodelay;', details)
        self.assertIn('limit_conn sdow_details_active 1;', details)
        self.assertIn('proxy_ignore_client_abort on;', details)
        self.assertNotIn('limit_req ', health)
        self.assertNotIn('limit_conn ', health)

    @unittest.skipUnless(supports_http2_directive() and shutil.which('openssl'), 'nginx 1.25.1+ and openssl are required')
    def test_nginx_limits_search_and_details_but_not_health(self):
        active = threading.Barrier(4, timeout=5)
        release = threading.Event()
        received = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
                received.append(body)
                if body == b'badgateway':
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                if body == b'timeout':
                    time.sleep(2)
                    return
                if body == b'hold':
                    active.wait()
                    release.wait(timeout=8)
                self.send_response(503 if body == b'unavailable' else 200)
                self.send_header('Access-Control-Allow-Origin', 'https://example.org')
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(b'{"error":"upstream"}' if body == b'unavailable' else b'{}')

            def do_GET(self):
                self.send_response(200)
                self.end_headers()

            def do_OPTIONS(self):
                self.send_response(200)
                self.send_header('Access-Control-Allow-Origin', 'https://example.org')
                self.send_header('Access-Control-Allow-Methods', 'POST')
                self.send_header('Access-Control-Allow-Headers', 'Content-Type')
                self.end_headers()

            def log_message(self, *args):
                pass

        # Model the Gunicorn thread pool with the actual candidate default.
        variables = (GCP / 'variables.tf').read_text()
        worker_threads = int(re.search(r'variable "gunicorn_threads" \{.*?default\s*=\s*(\d+)',
                                       variables, re.S).group(1))
        workers = concurrent.futures.ThreadPoolExecutor(max_workers=worker_threads)
        self.addCleanup(workers.shutdown)

        class BoundedServer(http.server.HTTPServer):
            def process_request(self, request, client_address):
                workers.submit(self.serve_request, request, client_address)

            def serve_request(self, request, client_address):
                try:
                    self.finish_request(request, client_address)
                finally:
                    self.shutdown_request(request)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            cert, key = root / 'cert.pem', root / 'key.pem'
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                            '-keyout', str(key), '-out', str(cert), '-days', '1',
                            '-subj', '/CN=localhost'], check=True, capture_output=True)
            backend = BoundedServer(('127.0.0.1', 0), Handler)
            thread = threading.Thread(target=backend.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(backend.server_close)
            self.addCleanup(backend.shutdown)
            with socket.socket() as sock, socket.socket() as timeout_sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
                timeout_sock.bind(('127.0.0.1', 0))
                timeout_port = timeout_sock.getsockname()[1]
            conf = (GCP / 'nginx-https.conf').read_text()
            # Expose the rate decision only in the fixture so the test needs no timing threshold.
            conf = conf.replace('listen 443 ssl;', f'listen 127.0.0.1:{port} ssl;\n'
                                '    add_header X-Test-Rate-Limit $limit_req_status always;')
            conf = conf.replace('__HOST_PLACEHOLDER__', 'localhost')
            conf = conf.replace('/etc/sdow/tls/current/fullchain.pem', str(cert))
            conf = conf.replace('/etc/sdow/tls/current/privkey.pem', str(key))
            conf = conf.replace('127.0.0.1:8000', f'127.0.0.1:{backend.server_port}')
            # A second copy of the real server exercises /paths with a short
            # timeout without changing the long-running concurrency tests.
            server_start = conf.index('\nserver {')
            timeout_server = conf[server_start:].replace(f'127.0.0.1:{port} ssl', f'127.0.0.1:{timeout_port} ssl', 1)
            timeout_server = timeout_server.replace('proxy_read_timeout 65s;', 'proxy_read_timeout 1s;', 1)
            conf += timeout_server
            conf = conf.replace('/var/lib/sdow-control/unhealthy', str(root / 'unhealthy'))
            # Simulate independent clients on the same loopback address in this fixture only.
            conf = conf.replace('POST $binary_remote_addr;', 'POST "$binary_remote_addr:$http_x_test_client";')
            config = root / 'nginx.conf'
            nginx = shutil.which('nginx')
            build = subprocess.run([nginx, '-V'], capture_output=True, text=True).stderr
            load = ''
            if '--with-http_v2_module=dynamic' in build:
                modules = list(Path('/usr/lib/nginx/modules').glob('ngx_http_v2_module.so'))
                self.assertTrue(modules, 'dynamic nginx HTTP/2 module not found')
                load = f'load_module {modules[0]};\n'
            config.write_text(load + f'pid {root}/nginx.pid;\nerror_log {root}/error.log;\nevents {{}}\n'
                              + f'http {{ access_log off; client_body_temp_path {root}/body; '
                              + f'proxy_temp_path {root}/proxy; fastcgi_temp_path {root}/fastcgi; '
                              + f'uwsgi_temp_path {root}/uwsgi; scgi_temp_path {root}/scgi;\n{conf}\n}}\n')
            checked = subprocess.run([nginx, '-p', str(root), '-c', str(config), '-t'],
                                     capture_output=True, text=True)
            self.assertEqual(checked.returncode, 0, checked.stderr)
            process = subprocess.Popen([nginx, '-p', str(root), '-c', str(config), '-g', 'daemon off;'],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            def stop_nginx():
                process.terminate()
                try:
                    process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()
            self.addCleanup(stop_nginx)
            context = ssl._create_unverified_context()

            def request(path, body=None, client='default', method=None, expected_limit=None, target_port=None):
                conn = http.client.HTTPSConnection('127.0.0.1', target_port or port, context=context, timeout=6)
                try:
                    headers = {'Origin': 'https://example.org', 'X-Test-Client': client}
                    if method == 'OPTIONS':
                        headers['Access-Control-Request-Method'] = 'POST'
                        headers['Access-Control-Request-Headers'] = 'content-type'
                    elif path in ('/paths', '/details'):
                        headers['Content-Type'] = 'application/json'
                    conn.request(method or ('GET' if path == '/ok' else 'POST'), path, body, headers)
                    response = conn.getresponse()
                    data = response.read()
                    self.assertEqual(response.getheader('X-Content-Type-Options'), 'nosniff')
                    self.assertEqual(response.getheader('Strict-Transport-Security'), 'max-age=2592000')
                    if path == '/ok':
                        return response.status
                    upstream = response.status == 200 or body == b'unavailable'
                    self.assertEqual(response.getheader('Access-Control-Allow-Origin'),
                                     'https://example.org' if upstream else '*')
                    if method == 'OPTIONS':
                        self.assertIn('POST', response.getheader('Access-Control-Allow-Methods'))
                        self.assertIn('content-type', response.getheader('Access-Control-Allow-Headers').lower())
                        self.assertIsNone(response.getheader('X-Test-Rate-Limit'))
                    elif response.status >= 400:
                        self.assertEqual(response.getheader('Content-Type'), 'application/json')
                        error = json.loads(data)['error']
                        self.assertTrue(error)
                        if upstream:
                            self.assertEqual(error, 'upstream')
                    if expected_limit is not None:
                        self.assertEqual(response.getheader('X-Test-Rate-Limit'), expected_limit)
                    return response.status
                finally:
                    conn.close()

            for attempt in range(100):
                if process.poll() is not None:
                    self.fail('nginx failed to start: ' + process.stderr.read().decode())
                try:
                    self.assertEqual(request('/ok'), 200)
                    break
                except ConnectionRefusedError:
                    time.sleep(.05)
            else:
                self.fail('nginx did not start')

            self.assertEqual(request('/paths', b'x' * 4096, 'exact'), 200)
            self.assertEqual(request('/paths', b'x' * 4097, 'large'), 413)
            self.assertEqual(request('/paths', [b'x' * 4096, b'x'], 'chunked'), 413)
            self.assertEqual(received, [b'x' * 4096])
            self.assertEqual(request('/paths', b'unavailable', 'upstream'), 503)
            self.assertEqual(request('/paths', b'badgateway', 'gateway'), 502)
            self.assertEqual(request('/paths', b'timeout', 'timeout', target_port=timeout_port), 504)

            # A preflight and its JSON POST should spend just one search token.
            self.assertEqual(request('/paths', client='browser', method='OPTIONS'), 200)
            search_body = b'{"source":"A","target":"B"}'
            self.assertEqual(request('/paths', search_body, 'browser', expected_limit='PASSED'), 200)

            detail_body = b'{"ids":[1]}'
            self.assertEqual(request('/details', b'x' * 4097, 'details-large'), 413)
            self.assertEqual(request('/details', client='details-browser', method='OPTIONS'), 200)
            for _ in range(3):
                self.assertEqual(request('/details', detail_body, 'details-browser', expected_limit='PASSED'), 200)

            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                held = [
                    pool.submit(request, path, b'hold', client)
                    for path, client in [('/paths', 'a'), ('/paths', 'b'), ('/details', 'c')]
                ]
                try:
                    active.wait()
                    self.assertEqual(request('/paths', b'extra-search', 'd'), 503)
                    self.assertEqual(request('/details', b'extra-details', 'e'), 503)
                    self.assertNotIn(b'extra-search', received)
                    self.assertNotIn(b'extra-details', received)
                    self.assertEqual(request('/ok'), 200)
                    for path in ('/paths', '/details'):
                        self.assertEqual(request(path, method='OPTIONS'), 200)
                    self.assertTrue(all(not task.done() for task in held))
                finally:
                    release.set()
                self.assertEqual([task.result() for task in held], [200, 200, 200])
            self.assertEqual(request('/paths', b'recovered', 'd'), 200)
            self.assertEqual(request('/details', detail_body, 'e'), 200)

            barrier = threading.Barrier(8)

            def search():
                barrier.wait(timeout=5)
                return request('/paths')

            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                outcomes = list(pool.map(lambda _: search(), range(8)))
            self.assertIn(429, outcomes)
            self.assertIn(200, outcomes)
            detail_barrier = threading.Barrier(8)

            def details():
                detail_barrier.wait(timeout=5)
                return request('/details', detail_body, 'details-burst')

            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                outcomes = list(pool.map(lambda _: details(), range(8)))
            self.assertIn(429, outcomes)
            self.assertIn(200, outcomes)
            self.assertEqual(request('/ok'), 200)
            (root / 'unhealthy').write_text('scheduled_backup_failed\n')
            self.assertEqual(request('/ok'), 503)
            (root / 'unhealthy').unlink()
            self.assertEqual(request('/ok'), 200)

    def test_certificate_failed_install_and_rotation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            bindir = root / 'bin'
            bindir.mkdir()
            # Replace absolute paths only in a private copy; no real system files are touched.
            script = (GCP / 'install_tls.sh').read_text()
            for source, dest in [('/etc/sdow', root / 'etc/sdow'),
                                 ('/run/sdow-tls-install.lock', root / 'install.lock'),
                                 ('/opt/sdow/deploy/activate_https.sh', root / 'activate.sh')]:
                script = script.replace(source, str(dest))
            installer = root / 'install.sh'
            installer.write_text(script)
            activate = root / 'activate.sh'
            activate.write_text('#!/bin/sh\nexit "${FAIL_ACTIVATE:-0}"\n')
            activate.chmod(0o755)
            for name, body in {
                'flock': 'exit 0',
                'nginx': 'exit 0',
                'systemctl': 'exit 0',
                'openssl': '''case "$1 $*" in
                  *-checkhost*) echo 'does match certificate';;
                  'pkey '*'-in '*) echo valid;;
                  'pkey '*|'dgst '*) cat >/dev/null; echo valid;;
                  *) echo valid;;
                esac''',
            }.items():
                path = bindir / name
                path.write_text('#!/bin/sh\n' + body + '\n')
                path.chmod(0o755)
            # GNU mv -Tf is used on Debian; emulate its atomic rename on macOS.
            mv = bindir / 'mv'
            mv.write_text('#!/usr/bin/env python3\nimport os,sys\nos.replace(sys.argv[-2], sys.argv[-1])\n')
            mv.chmod(0o755)
            cert, key = root / 'cert.pem', root / 'key.pem'
            cert.write_text('certificate')
            key.write_text('private key')
            env = dict(os.environ, PATH=str(bindir) + os.pathsep + os.environ['PATH'])
            tls = root / 'etc/sdow/tls'
            def run(fail=False, certificate=cert):
                return subprocess.run(['bash', str(installer), 'example.com', str(certificate), str(key)],
                                      env=dict(env, FAIL_ACTIVATE='1' if fail else '0'),
                                      capture_output=True, text=True)
            self.assertNotEqual(run(certificate=root / 'missing').returncode, 0)
            self.assertEqual(list((tls / 'releases').glob('cert.*')), [])
            self.assertEqual(run().returncode, 0)
            first = (tls / 'current').resolve()
            self.assertNotEqual(run(fail=True).returncode, 0)
            self.assertEqual((tls / 'current').resolve(), first)
            self.assertEqual(list((tls / 'releases').glob('cert.*')), [first])
            self.assertEqual(run().returncode, 0)
            second = (tls / 'current').resolve()
            self.assertEqual(run().returncode, 0)
            third = (tls / 'current').resolve()
            self.assertEqual(set((tls / 'releases').glob('cert.*')), {second, third})
            self.assertEqual((third / 'privkey.pem').stat().st_mode & 0o777, 0o600)

    def test_issuance_installs_once_before_renewal_hook_is_added(self):
        script = (GCP / 'renew_cert.sh').read_text()
        self.assertLess(script.index('certbot certonly'), script.index("cat > /etc/letsencrypt/renewal-hooks/deploy/sdow"))
        self.assertEqual(script.count('/opt/sdow/deploy/install_tls.sh "$hostname"'), 1)


if __name__ == '__main__':
    unittest.main()
