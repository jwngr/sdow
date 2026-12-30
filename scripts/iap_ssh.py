#!/usr/bin/env python3
"""Reuse a single GCP IAP tunnel and OpenSSH ControlMaster across remote commands.

Avoids paying `gcloud` Python startup, IAP tunnel establishment, and SSH
handshakes on every remote invocation. Keeps tunnel state and control sockets
in a private 0700 runtime directory and preserves strict host key checking.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time

DEFAULT_KNOWN_HOSTS = Path.home() / '.ssh' / 'google_compute_known_hosts'
DEFAULT_PERSIST_SECONDS = 600
DEFAULT_START_TIMEOUT = 30.0
POLL_INTERVAL = 0.1


class TunnelError(RuntimeError):
    pass


def validate_spec(spec):
    for key in ('project', 'zone', 'instance'):
        value = spec.get(key)
        if not value or not re.fullmatch(r'[a-z][a-z0-9-]+', value):
            raise ValueError('Invalid ' + key)
    user = spec.get('user')
    if not user or not re.fullmatch(r'[a-z_][a-z0-9_-]*', user):
        raise ValueError('Invalid SSH user')
    instance_id = spec.get('id')
    if instance_id is not None and not re.fullmatch(r'[0-9]+', str(instance_id)):
        raise ValueError('Invalid instance ID')
    alias = spec.get('host_key_alias')
    if alias is not None and not re.fullmatch(r'[A-Za-z0-9._-]+', alias):
        raise ValueError('Invalid host key alias')


def runtime_dir():
    override = os.environ.get('SDOW_IAP_SSH_DIR')
    if override:
        base = Path(override).expanduser()
    else:
        xdg = os.environ.get('XDG_RUNTIME_DIR')
        parent = Path(xdg) if xdg else Path(tempfile.gettempdir())
        base = parent / f'sdow-iap-ssh-{os.getuid()}'
    if base.is_symlink():
        raise TunnelError('Refusing to use symlinked IAP SSH runtime directory')
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = base.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise TunnelError('IAP SSH runtime directory is not owned by the current user')
    if stat.S_IMODE(info.st_mode) != 0o700:
        os.chmod(base, 0o700)
    return base


def _norm_path(value):
    if not value:
        return ''
    return str(Path(value).expanduser().resolve(strict=False))


def session_key(spec):
    # Keep filenames short so macOS Unix domain socket paths stay well under 104 bytes.
    payload = json.dumps({
        'project': spec['project'],
        'zone': spec['zone'],
        'instance': spec['instance'],
        'user': spec['user'],
        'id': str(spec['id']) if spec.get('id') is not None else '',
        'key': _norm_path(spec.get('key')),
        'hosts': _norm_path(spec.get('hosts') or DEFAULT_KNOWN_HOSTS),
        'host_key_alias': spec.get('host_key_alias') or '',
    }, sort_keys=True)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()[:16]


def state_path(key, base=None):
    return (base or runtime_dir()) / f'{key}.json'


def socket_path(key, base=None):
    return (base or runtime_dir()) / f'{key}.sock'


def _allocate_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def _pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _port_open(port, timeout=0.25):
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=timeout):
            return True
    except OSError:
        return False


def _host_key_alias(spec):
    if spec.get('host_key_alias'):
        return spec['host_key_alias']
    if spec.get('id'):
        return 'compute.' + str(spec['id'])
    return None


def build_ssh_command(spec, port, control_path, command=None, *,
                      persist=DEFAULT_PERSIST_SECONDS, control_master='auto',
                      extra_flags=()):
    hosts = str(Path(spec.get('hosts') or DEFAULT_KNOWN_HOSTS).expanduser())
    argv = [
        'ssh',
        '-T',
        '-p', str(port),
        '-o', 'BatchMode=yes',
        '-o', 'StrictHostKeyChecking=yes',
        '-o', 'UserKnownHostsFile=' + hosts,
        '-o', 'ControlPath=' + str(control_path),
        '-o', 'ControlMaster=' + control_master,
        '-o', f'ControlPersist={int(persist)}',
        '-o', 'ServerAliveInterval=30',
        '-o', 'ServerAliveCountMax=3',
    ]
    alias = _host_key_alias(spec)
    if alias:
        argv.extend(['-o', 'HostKeyAlias=' + alias])
    if spec.get('key'):
        argv.extend(['-i', str(Path(spec['key']).expanduser()), '-o', 'IdentitiesOnly=yes'])
    argv.extend(extra_flags)
    argv.append(f"{spec['user']}@127.0.0.1")
    if command is not None:
        argv.append(command)
    return argv


def _read_state(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _write_state(path, data):
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix='.state-')
    try:
        os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, 'w') as fh:
            json.dump(data, fh, sort_keys=True)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _control_check(spec, port, control_path):
    if not control_path.exists():
        return False
    cmd = [
        'ssh', '-O', 'check',
        '-p', str(port),
        '-o', 'ControlPath=' + str(control_path),
        f"{spec['user']}@127.0.0.1",
    ]
    result = subprocess.run(cmd, capture_output=True)
    return result.returncode == 0


def _control_exit(spec, port, control_path):
    if not control_path.exists():
        return
    cmd = [
        'ssh', '-O', 'exit',
        '-p', str(port),
        '-o', 'ControlPath=' + str(control_path),
        f"{spec['user']}@127.0.0.1",
    ]
    subprocess.run(cmd, capture_output=True)


def _terminate_pid(pid):
    if not _pid_alive(pid):
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return
        time.sleep(0.05)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def active_session(spec, *, base=None):
    """Return active session dict if the IAP tunnel for spec is alive, else None."""
    validate_spec(spec)
    key = session_key(spec)
    try:
        base = base or runtime_dir()
    except TunnelError:
        return None
    path = state_path(key, base)
    state = _read_state(path)
    if not state:
        return None
    pid = state.get('pid')
    port = state.get('port')
    if not isinstance(port, int) or not _pid_alive(pid) or not _port_open(port):
        return None
    return state


def active_ssh_command(target, command, *, base=None):
    """Return a multiplexed `ssh` argv for `target` if its IAP tunnel is active."""
    state = active_session(target, base=base)
    if not state:
        return None
    control_path = Path(state['socket'])
    persist = state.get('persist', DEFAULT_PERSIST_SECONDS)
    return build_ssh_command(target, state['port'], control_path, command, persist=persist)


def start_session(spec, *, port=None, persist=DEFAULT_PERSIST_SECONDS,
                  timeout=DEFAULT_START_TIMEOUT, base=None):
    """Start (or reuse) a persistent IAP tunnel and warm up the SSH ControlMaster."""
    validate_spec(spec)
    base = base or runtime_dir()
    key = session_key(spec)
    s_path = state_path(key, base)
    c_path = socket_path(key, base)

    existing = active_session(spec, base=base)
    if existing:
        return existing

    # Clean up any stale state/socket before launching a fresh tunnel.
    stale = _read_state(s_path)
    if stale:
        _terminate_pid(stale.get('pid'))
        try:
            s_path.unlink()
        except OSError:
            pass
    try:
        c_path.unlink()
    except OSError:
        pass

    listen_port = int(port) if port else _allocate_port()
    tunnel_cmd = [
        'gcloud', 'compute', 'start-iap-tunnel',
        spec['instance'], '22',
        '--project=' + spec['project'],
        '--zone=' + spec['zone'],
        f'--local-host-port=127.0.0.1:{listen_port}',
        '--quiet',
    ]
    try:
        proc = subprocess.Popen(
            tunnel_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        raise TunnelError('Failed to start gcloud IAP tunnel.') from None

    deadline = time.monotonic() + timeout
    ready = False
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise TunnelError(f'IAP tunnel exited early (exit {proc.returncode}).')
        if _port_open(listen_port):
            ready = True
            break
        time.sleep(POLL_INTERVAL)
    if not ready:
        _terminate_pid(proc.pid)
        raise TunnelError('Timed out waiting for IAP tunnel to listen on localhost.')

    # Establish the SSH ControlMaster so subsequent calls reuse the TCP + SSH session.
    warmup = build_ssh_command(spec, listen_port, c_path, 'true', persist=persist)
    result = subprocess.run(warmup, capture_output=True)
    if result.returncode != 0:
        _terminate_pid(proc.pid)
        raise TunnelError(f'SSH ControlMaster handshake failed (exit {result.returncode}).')

    state = {
        'key_id': key,
        'pid': proc.pid,
        'port': listen_port,
        'socket': str(c_path),
        'persist': int(persist),
        'project': spec['project'],
        'zone': spec['zone'],
        'instance': spec['instance'],
        'user': spec['user'],
        'started_at': int(time.time()),
    }
    _write_state(s_path, state)
    return state


def stop_session(spec, *, base=None):
    validate_spec(spec)
    base = base or runtime_dir()
    key = session_key(spec)
    s_path = state_path(key, base)
    c_path = socket_path(key, base)
    state = _read_state(s_path)
    if state:
        _control_exit(spec, state.get('port', 0), c_path)
        _terminate_pid(state.get('pid'))
        try:
            s_path.unlink()
        except OSError:
            pass
    try:
        c_path.unlink()
    except OSError:
        pass
    return bool(state)


def stop_all_sessions(*, base=None):
    base = base or runtime_dir()
    stopped = 0
    for s_path in sorted(base.glob('*.json')):
        state = _read_state(s_path)
        if state:
            c_path = Path(state.get('socket', ''))
            if c_path.name and state.get('user') and state.get('port'):
                _control_exit({'user': state['user']}, state['port'], c_path)
            _terminate_pid(state.get('pid'))
            try:
                c_path.unlink()
            except OSError:
                pass
            stopped += 1
        try:
            s_path.unlink()
        except OSError:
            pass
    return stopped


def status_session(spec, *, base=None):
    validate_spec(spec)
    base = base or runtime_dir()
    key = session_key(spec)
    state = _read_state(state_path(key, base))
    if not state:
        return {'active': False}
    pid_alive = _pid_alive(state.get('pid'))
    port_open = isinstance(state.get('port'), int) and _port_open(state['port'])
    control_alive = port_open and _control_check(spec, state['port'], Path(state['socket']))
    return {
        'active': bool(pid_alive and port_open),
        'control_master': bool(control_alive),
        'pid': state.get('pid'),
        'port': state.get('port'),
        'project': state.get('project'),
        'zone': state.get('zone'),
        'instance': state.get('instance'),
        'user': state.get('user'),
    }


def _spec_from_args(args):
    spec = {}
    if getattr(args, 'target', None):
        spec.update(json.loads(args.target.read_text()))
    for field in ('project', 'zone', 'instance', 'user', 'id', 'key', 'hosts', 'host_key_alias'):
        val = getattr(args, field, None)
        if val is not None:
            spec[field] = str(val)
    validate_spec(spec)
    return spec


def _add_target_args(parser):
    parser.add_argument('--target', type=Path, help='Private deployment target JSON (same schema as deploy_gcp_app.py)')
    parser.add_argument('--project', help='GCP project ID')
    parser.add_argument('--zone', help='GCP zone')
    parser.add_argument('--instance', help='VM instance name')
    parser.add_argument('--user', help='SSH username')
    parser.add_argument('--id', help='Numeric GCE instance ID (sets HostKeyAlias=compute.<id>)')
    parser.add_argument('--key', type=Path, help='SSH private key path')
    parser.add_argument('--hosts', type=Path, help='Verified known_hosts file path')
    parser.add_argument('--host-key-alias', help='Explicit OpenSSH HostKeyAlias')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)

    p_start = sub.add_parser('start', help='Start (or reuse) a persistent IAP tunnel and SSH ControlMaster')
    _add_target_args(p_start)
    p_start.add_argument('--port', type=int, help='Localhost TCP port (default: auto-allocate)')
    p_start.add_argument('--persist', type=int, default=DEFAULT_PERSIST_SECONDS,
                         help=f'OpenSSH ControlPersist seconds (default: {DEFAULT_PERSIST_SECONDS})')
    p_start.add_argument('--timeout', type=float, default=DEFAULT_START_TIMEOUT,
                         help=f'Seconds to wait for IAP tunnel startup (default: {DEFAULT_START_TIMEOUT})')

    p_run = sub.add_parser('run', help='Run a remote command over the multiplexed IAP SSH connection')
    _add_target_args(p_run)
    p_run.add_argument('--persist', type=int, default=DEFAULT_PERSIST_SECONDS)
    p_run.add_argument('--timeout', type=float, default=DEFAULT_START_TIMEOUT)
    p_run.add_argument('--no-auto-start', action='store_true',
                       help='Fail instead of starting a tunnel if none is running')
    p_run.add_argument('command', nargs=argparse.REMAINDER, help='Remote command (prefix with --)')

    p_status = sub.add_parser('status', help='Check tunnel and SSH ControlMaster status')
    _add_target_args(p_status)

    p_stop = sub.add_parser('stop', help='Stop the persistent IAP tunnel and SSH ControlMaster')
    _add_target_args(p_stop)

    sub.add_parser('stop-all', help='Stop all persistent IAP tunnels for the current user')

    args = parser.parse_args(argv)
    if args.action == 'stop-all':
        count = stop_all_sessions()
        print(json.dumps({'stopped': count}))
        return 0

    spec = _spec_from_args(args)
    if args.action == 'start':
        state = start_session(spec, port=args.port, persist=args.persist, timeout=args.timeout)
        print(json.dumps({
            'active': True,
            'pid': state['pid'],
            'port': state['port'],
            'project': state['project'],
            'zone': state['zone'],
            'instance': state['instance'],
            'user': state['user'],
        }, sort_keys=True))
        return 0
    if args.action == 'status':
        info = status_session(spec)
        print(json.dumps(info, sort_keys=True))
        return 0 if info['active'] else 1
    if args.action == 'stop':
        stopped = stop_session(spec)
        print(json.dumps({'stopped': stopped}))
        return 0
    if args.action == 'run':
        cmd_parts = list(args.command)
        if cmd_parts and cmd_parts[0] == '--':
            cmd_parts = cmd_parts[1:]
        if not cmd_parts:
            parser.error('run requires a remote command')
        remote_cmd = cmd_parts[0] if len(cmd_parts) == 1 else ' '.join(cmd_parts)
        state = active_session(spec)
        if not state:
            if args.no_auto_start:
                raise TunnelError('No active IAP SSH tunnel for this target. Run `iap_ssh.py start` first.')
            state = start_session(spec, persist=args.persist, timeout=args.timeout)
        ssh_argv = build_ssh_command(spec, state['port'], Path(state['socket']), remote_cmd,
                                     persist=state.get('persist', args.persist))
        return subprocess.run(ssh_argv).returncode
    return 1


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (TunnelError, ValueError) as error:
        print(f'IAP SSH: {error}', file=sys.stderr)
        raise SystemExit(1) from None
