#!/usr/bin/env python3
"""Release gate for repo.cylo.net/teamspeak3:3.13.7-4. Run it on the builder.

Usage: release/release-gate.py repo.cylo.net/teamspeak3:3.13.7-4

Exits 0 only when the exact local image passes every check below and the
authenticated registry reports the tag definitively absent:

- image: 3.13.7-2's layers plus one layer, the committed start script, and
  SERVERADMIN_PASSWORD empty in the image configuration (no Letmein123);
- missing or empty SERVERADMIN_PASSWORD: the container exits non-zero, sends
  no installed callback and sets nothing up;
- fresh install with a dummy password that contains " \\ ' $ space | /:
  ServerQuery login with it, a wrong password is refused, the voice, query
  and file ports follow VOICE_PORT/QUERY_PORT/FILE_PORT, the web panel
  answers, one installed callback, one ts3server process with the password
  on no command line, and the password in neither the container log nor
  /data;
- restart: same server, data, ports and password, no second callback;
- new container on the same volume with new ports (a server move): the
  virtual server moves to the new voice port and stops listening on the old
  one, same server, channel and privilege keys, ts3web's config.php has one
  block with the new query port, one more installed callback;
- upgrade from 3.13.7-3 on the same volume with new ports (3.13.7-3 started
  twice, so config.php has two blocks): same checks as the server move.

The installed callback goes to a local HTTPS mock that answers as
api.cylo.io/api.cylo.net on a private Docker network; the containers trust a
throwaway CA added to their CA bundle. Nothing is sent to the real API.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid

spec = importlib.util.spec_from_file_location('registry_check', Path(__file__).with_name('registry-check.py'))
registry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(registry)
if len(sys.argv) != 2 or sys.argv[1] != registry.EXPECTED:
    raise SystemExit('Usage: release-gate.py ' + registry.EXPECTED)
image = sys.argv[1]
repo_root = Path(__file__).resolve().parent.parent
run_id = 'ts3-gate-' + uuid.uuid4().hex[:10]
work = Path(tempfile.mkdtemp(prefix=run_id + '-'))
label = 'appbox.release-gate=' + run_id
network = run_id + '-net'
containers = []
volumes = []
networks = []
# Dummy install values. The form only allows letters and digits; the fresh
# install also proves that no shell or ini parsing touches the password.
password = 'Gate"\\\'$ x|y/' + secrets.token_hex(8)
upgrade_password = 'Gate' + secrets.token_hex(8)
secret_values = (password, upgrade_password)
instance_id = '900000118'
ports_a = {'VOICE_PORT': '41001', 'QUERY_PORT': '41002', 'FILE_PORT': '41003'}
ports_b = {'VOICE_PORT': '41101', 'QUERY_PORT': '41102', 'FILE_PORT': '41103'}

MOCK = r'''
import http.server, json, ssl
class Handler(http.server.BaseHTTPRequestHandler):
    def handle_one(self, method):
        length = int(self.headers.get('Content-Length') or 0)
        if length:
            self.rfile.read(length)
        print(json.dumps({'method': method, 'host': self.headers.get('Host'), 'path': self.path,
                          'token': self.headers.get('X-Cylo-Callback-Token')}), flush=True)
        ok = method == 'POST' and self.path.startswith('/v1/apps/installed/')
        body = b'{"status":"success"}' if ok else b'{}'
        self.send_response(200 if ok else 404)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_POST(self):
        self.handle_one('POST')
    def do_GET(self):
        self.handle_one('GET')
    def log_message(self, *args):
        pass
server = http.server.ThreadingHTTPServer(('0.0.0.0', 443), Handler)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain('/mock/server.crt', '/mock/server.key')
server.socket = context.wrap_socket(server.socket, server_side=True)
print('READY', flush=True)
server.serve_forever()
'''


def redact(text):
    for value in secret_values:
        text = text.replace(value, '[redacted]')
    return text


def command(args, timeout=300, check=True):
    p = subprocess.run(args, capture_output=True, timeout=timeout)
    if check and p.returncode:
        # Never print the arguments: they carry the dummy passwords.
        raise RuntimeError('Builder command failed: ' + redact(p.stderr.decode(errors='replace')[-1500:]))
    return p


def out(args, timeout=300):
    return command(args, timeout).stdout.decode()


def logs(name):
    p = command(['docker', 'logs', name], check=False)
    return p.stdout.decode(errors='replace') + p.stderr.decode(errors='replace')


def show_logs(name):
    print('--- last log lines of ' + name, flush=True)
    print(redact(logs(name))[-4000:], flush=True)


def make_tls():
    mock = work / 'mock'
    mock.mkdir()
    (mock / 'mock.py').write_text(MOCK)
    (work / 'ext.cnf').write_text('subjectAltName=DNS:api.cylo.io,DNS:api.cylo.net\nextendedKeyUsage=serverAuth\n')
    command(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2',
             '-keyout', str(work / 'ca.key'), '-out', str(work / 'ca.crt'), '-subj', '/CN=' + run_id + ' CA',
             '-addext', 'basicConstraints=critical,CA:TRUE', '-addext', 'keyUsage=critical,keyCertSign,cRLSign'])
    command(['openssl', 'req', '-newkey', 'rsa:2048', '-nodes', '-keyout', str(mock / 'server.key'),
             '-out', str(work / 'server.csr'), '-subj', '/CN=api.cylo.io'])
    command(['openssl', 'x509', '-req', '-in', str(work / 'server.csr'), '-CA', str(work / 'ca.crt'),
             '-CAkey', str(work / 'ca.key'), '-CAcreateserial', '-days', '2',
             '-extfile', str(work / 'ext.cnf'), '-out', str(mock / 'server.crt')])
    bundle = out(['docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'cat', image,
                  '/etc/ssl/certs/ca-certificates.crt'])
    (work / 'ca-bundle.crt').write_text(bundle + (work / 'ca.crt').read_text())
    for path in [work, mock] + list(mock.iterdir()) + [work / 'ca-bundle.crt']:
        os.chmod(path, 0o755 if path.is_dir() else 0o644)


def start_mock():
    command(['docker', 'network', 'create', '--label', label, network])
    networks.append(network)
    name = run_id + '-mock'
    command(['docker', 'run', '-d', '--name', name, '--label', label, '--network', network,
             '--network-alias', 'api.cylo.io', '--network-alias', 'api.cylo.net',
             '-v', str(work / 'mock') + ':/mock:ro', '--entrypoint', 'python3', registry.CURRENT, '/mock/mock.py'])
    containers.append(name)
    for _ in range(60):
        if 'READY' in logs(name):
            return name
        time.sleep(1)
    show_logs(name)
    raise RuntimeError('Mock API did not start')


def callbacks(mock):
    found = []
    for line in logs(mock).splitlines():
        if line.startswith('{'):
            record = json.loads(line)
            if record['method'] == 'POST' and record['path'] == '/v1/apps/installed/' + instance_id:
                found.append(record)
    return found


def new_volume(suffix):
    name = run_id + '-' + suffix
    command(['docker', 'volume', 'create', '--label', label, name])
    volumes.append(name)
    return name


def launch(suffix, selected_image, volume, admin_password, ports=ports_a):
    name = run_id + '-' + suffix
    args = ['docker', 'run', '-d', '--platform', 'linux/amd64', '--name', name, '--label', label,
            '--init', '--network', network,
            '-p', '127.0.0.1::' + ports['QUERY_PORT'], '-p', '127.0.0.1::' + ports['FILE_PORT'], '-p', '127.0.0.1::80',
            '-v', volume + ':/data',
            '-v', str(work / 'ca-bundle.crt') + ':/etc/ssl/certs/ca-certificates.crt:ro',
            '-e', 'INSTANCE_ID=' + instance_id]
    for key, value in ports.items():
        args += ['-e', key + '=' + value]
    if admin_password is not None:
        args += ['-e', 'SERVERADMIN_PASSWORD=' + admin_password]
    command(args + [selected_image])
    containers.append(name)
    return name


def host_port(name, port):
    binding = out(['docker', 'port', name, port + '/tcp']).strip().splitlines()[0]
    return int(binding.rsplit(':', 1)[1])


def escape(value):
    return value.replace('\\', '\\\\').replace('/', '\\/').replace(' ', '\\s').replace('|', '\\p')


class Query:
    def __init__(self, port):
        self.sock = socket.create_connection(('127.0.0.1', port), timeout=10)
        self.buffer = b''
        while self.buffer.count(b'\n') < 2:
            self.read()
        self.buffer = b''

    def read(self):
        data = self.sock.recv(65536)
        if not data:
            raise ConnectionError('ServerQuery closed the connection')
        self.buffer += data

    def run(self, text):
        self.sock.sendall(text.encode() + b'\n')
        while True:
            match = re.search(rb'error id=(\d+) msg=(\S*)[^\n]*\n', self.buffer)
            if match:
                break
            self.read()
        body = self.buffer[:match.start()].decode(errors='replace').strip()
        self.buffer = self.buffer[match.end():]
        return int(match.group(1)), body

    def close(self):
        try:
            self.sock.sendall(b'quit\n')
        except OSError:
            pass
        self.sock.close()


def login(name, admin_password, ports=ports_a):
    query = Query(host_port(name, ports['QUERY_PORT']))
    code, _ = query.run('login serveradmin ' + escape(admin_password))
    if code:
        query.close()
        return None, code
    code, _ = query.run('use sid=1')
    assert code == 0, 'use sid=1 failed: %d' % code
    return query, 0


def wait_login(name, admin_password, ports=ports_a, limit=180):
    last = ''
    for _ in range(limit // 2):
        state = out(['docker', 'inspect', '--format', '{{.State.Running}}', name]).strip()
        if state != 'true':
            show_logs(name)
            raise RuntimeError(name + ' stopped')
        try:
            query, code = login(name, admin_password, ports)
            if query:
                return query
            last = 'login error %d' % code
        except (OSError, ConnectionError) as error:
            last = type(error).__name__
        time.sleep(2)
    show_logs(name)
    raise RuntimeError('ServerQuery login did not succeed: ' + last)


def field(body, key):
    match = re.search(r'(?:^|[ |])' + key + r'=(\S*)', body)
    return match.group(1) if match else None


def server_state(query):
    code, info = query.run('serverinfo')
    assert code == 0
    code, channels = query.run('channellist')
    assert code == 0
    code, keys = query.run('privilegekeylist')
    key_count = 0 if code == 1281 else len(keys.split('|'))
    assert code in (0, 1281), 'privilegekeylist failed: %d' % code
    return {'uid': field(info, 'virtualserver_unique_identifier'),
            'channel': 'channel_name=gate\\spreserved' in channels,
            'keys': key_count}


def check_web(name):
    url = 'http://127.0.0.1:%d/' % host_port(name, '80')
    last = ''
    for _ in range(30):
        try:
            with urllib.request.urlopen(url, timeout=10) as response:
                body = response.read()
                assert response.status == 200
                assert b'<?php' not in body and b'<html' in body.lower()
                return
        except Exception as error:
            last = type(error).__name__ + ': ' + str(error)
            time.sleep(2)
    raise RuntimeError('Web panel did not answer: ' + last)


def check_file_port(name, ports=ports_a):
    with socket.create_connection(('127.0.0.1', host_port(name, ports['FILE_PORT'])), timeout=10):
        pass
    ini = out(['docker', 'exec', name, 'cat', '/data/ts3server.ini'])
    assert 'query_port=' + ports['QUERY_PORT'] + '\n' in ini, 'query_port does not follow QUERY_PORT'
    assert 'filetransfer_port=' + ports['FILE_PORT'] + '\n' in ini, 'filetransfer_port does not follow FILE_PORT'
    assert 'default_voice_port=' + ports['VOICE_PORT'] + '\n' in ini


def check_not_logged(name, values):
    text = logs(name)
    for value in values:
        assert value not in text, 'Password found in the container log of ' + name
    assert 'Letmein123' not in text


def check_not_stored(name, values):
    for value in values:
        p = command(['docker', 'exec', name, 'grep', '-rlF', value, '/data', '/etc/supervisor'],
                     check=False)
        assert p.returncode == 1, 'Password found in files of %s: %s' % (name, p.stdout.decode().strip())
    # The one copy outside the environment is the private ini ts3server reads.
    mode = out(['docker', 'exec', name, 'stat', '-c', '%a %U %G', '/run/ts3server', '/run/ts3server/ts3server.ini'])
    assert mode.split('\n')[:2] == ['700 teamspeak3 teamspeak3', '600 teamspeak3 teamspeak3'], mode


def udp_ports(name):
    text = out(['docker', 'exec', name, 'cat', '/proc/net/udp', '/proc/net/udp6'])
    found = set()
    for line in text.splitlines():
        fields = line.split()
        if len(fields) > 1 and ':' in fields[1] and fields[0] != 'sl':
            found.add(int(fields[1].rsplit(':', 1)[1], 16))
    return found


def check_voice(name, ports, old=None, limit=60):
    want = int(ports['VOICE_PORT'])
    for _ in range(limit):
        found = udp_ports(name)
        if want in found:
            break
        time.sleep(1)
    assert want in found, 'nothing listens on UDP %d: %s' % (want, sorted(found))
    if old:
        assert int(old['VOICE_PORT']) not in found, 'still listening on old UDP ' + old['VOICE_PORT']


def check_processes(name, values):
    text = out(['docker', 'exec', name, 'ps', '-eo', 'args'])
    for value in values:
        assert value not in text, 'Password found on a command line in ' + name
    count = out(['docker', 'exec', name, 'sh', '-c', 'pgrep -x ts3server | wc -l']).strip()
    assert count == '1', 'expected one ts3server process, found ' + count
    # supervisorctl exits 3 when any program is not running; post-start has exited.
    status = command(['docker', 'exec', name, 'supervisorctl', 'status'], check=False).stdout.decode()
    assert re.search(r'^ts3server\s+RUNNING', status, re.M), status
    assert re.search(r'^ts3-post-start\s+EXITED', status, re.M), status
    assert 'exited: ts3-post-start (exit status 0; expected)' in logs(name), 'post-start did not exit 0'


def check_config(name, ports):
    text = out(['docker', 'exec', name, 'cat', '/data/ts3web/config.php'])
    assert text.count('<?php') == 1, 'config.php has %d blocks' % text.count('<?php')
    assert "['tport']= %s;" % ports['QUERY_PORT'] in text, 'config.php does not follow QUERY_PORT'


def wait_log(name, text, limit=60):
    for _ in range(limit):
        if text in logs(name):
            return
        time.sleep(1)
    show_logs(name)
    raise RuntimeError('log line not found: ' + text)


def wait_callbacks(mock, count, limit=60):
    for _ in range(limit):
        if len(callbacks(mock)) >= count:
            break
        time.sleep(1)
    time.sleep(3)
    found = len(callbacks(mock))
    assert found == count, 'expected %d installed callbacks, got %d' % (count, found)


def refused(suffix, mock, env_password):
    before = len(callbacks(mock))
    volume = new_volume(suffix)
    name = launch(suffix, image, volume, env_password)
    status = command(['docker', 'wait', name], timeout=120).stdout.decode().strip()
    assert status not in ('', '0'), 'container exited with status ' + status
    assert 'refusing to start TeamSpeak' in logs(name)
    changed = out(['docker', 'diff', name])
    assert not re.search(r'^[AC] /app', changed, re.M), 'install marker written'
    listing = out(['docker', 'run', '--rm', '--network', 'none', '-v', volume + ':/data',
                   '--entrypoint', 'ls', image, '-A', '/data']).split()
    assert not any(entry.startswith('ts3server') for entry in listing), 'server files created'
    time.sleep(3)
    assert len(callbacks(mock)) == before, 'installed callback sent'
    print('PASS refused (%s): exit %s, no server set up, no callback' % (suffix, status), flush=True)


try:
    # --- the image itself ---------------------------------------------------
    details = json.loads(out(['docker', 'image', 'inspect', image]))[0]
    for reference in (registry.BASE, registry.CURRENT):
        command(['docker', 'pull', '-q', reference], timeout=600)
    current = json.loads(out(['docker', 'image', 'inspect', registry.BASE]))[0]
    assert details['Architecture'] == 'amd64' and details['Os'] == 'linux'
    layers, base_layers = details['RootFS']['Layers'], current['RootFS']['Layers']
    assert layers[:len(base_layers)] == base_layers and len(layers) == len(base_layers) + 1, \
        'image is not 3.13.7-2 plus one layer'
    env = details['Config']['Env']
    assert 'SERVERADMIN_PASSWORD=' in env and not any('Letmein123' in item for item in env)
    assert [item for item in env if not item.startswith('SERVERADMIN_PASSWORD=')] == \
        [item for item in current['Config']['Env'] if not item.startswith('SERVERADMIN_PASSWORD=')]
    assert details['Config']['Cmd'] == current['Config']['Cmd'] == ['/start-teamspeak3']
    script = out(['docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'sh', image, '-c',
                  'stat -c %a /start-teamspeak3; sha256sum /start-teamspeak3; bash -n /start-teamspeak3 && echo syntax-ok'])
    expected = hashlib.sha256((repo_root / 'start-teamspeak3.sh').read_bytes()).hexdigest()
    assert script.split() == ['755', expected, '/start-teamspeak3', 'syntax-ok'], script
    print('PASS image: 3.13.7-2 layers plus the start script; SERVERADMIN_PASSWORD is empty', flush=True)

    make_tls()
    mock = start_mock()

    # --- no password: fail closed --------------------------------------------
    refused('unset', mock, None)
    refused('empty', mock, '')

    # --- fresh install --------------------------------------------------------
    fresh_volume = new_volume('fresh')
    fresh = launch('fresh', image, fresh_volume, password)
    query = wait_login(fresh, password)
    code, created = query.run('channelcreate channel_name=gate\\spreserved channel_flag_permanent=1')
    assert code == 0, 'channelcreate failed: %d' % code
    fresh_state = server_state(query)
    query.close()
    assert fresh_state['uid'] and fresh_state['channel'] and fresh_state['keys'] >= 1, fresh_state
    wrong, code = login(fresh, upgrade_password)
    assert wrong is None and code == 520, 'wrong password not refused: %d' % code
    check_web(fresh)
    check_file_port(fresh)
    wait_callbacks(mock, 1)
    check_voice(fresh, ports_a)
    wait_log(fresh, 'voice port: listening on UDP ' + ports_a['VOICE_PORT'])
    check_processes(fresh, secret_values)
    check_config(fresh, ports_a)
    fresh_log = logs(fresh)
    assert 'password= "(hidden)"' in fresh_log, 'serveradmin box not redacted'
    assert 'apikey= "(hidden)"' in fresh_log, 'API key not redacted'
    check_not_logged(fresh, secret_values)
    check_not_stored(fresh, secret_values)
    print('PASS fresh: login with a special-character password, wrong password refused, ports, web panel, '
          'one callback, one ts3server, password and API key not logged or stored', flush=True)

    # --- restart --------------------------------------------------------------
    command(['docker', 'restart', '--time', '30', fresh])
    query = wait_login(fresh, password)
    assert server_state(query) == fresh_state, 'server state changed on restart'
    query.close()
    check_web(fresh)
    check_voice(fresh, ports_a)
    wait_log(fresh, 'already uses UDP ' + ports_a['VOICE_PORT'])
    wait_callbacks(mock, 1, limit=5)
    check_processes(fresh, secret_values)
    check_not_logged(fresh, secret_values)
    print('PASS restart: same server, channel, keys, ports and password; no second callback', flush=True)
    command(['docker', 'stop', '--time', '30', fresh])

    # --- new container, same volume, new ports (server move) -------------------
    moved = launch('moved', image, fresh_volume, password, ports_b)
    query = wait_login(moved, password, ports_b)
    assert server_state(query) == fresh_state, 'server state changed on the move'
    query.close()
    wait_log(moved, 'voice port: moved virtual server 1 from UDP %s to UDP %s'
             % (ports_a['VOICE_PORT'], ports_b['VOICE_PORT']))
    check_voice(moved, ports_b, old=ports_a)
    check_web(moved)
    check_file_port(moved, ports_b)
    check_config(moved, ports_b)
    wait_callbacks(mock, 2)
    check_processes(moved, secret_values)
    check_not_logged(moved, secret_values)
    check_not_stored(moved, secret_values)
    print('PASS server move: voice port %s -> %s, old port closed, same server, channel and keys, '
          'one config.php block, one more callback' % (ports_a['VOICE_PORT'], ports_b['VOICE_PORT']), flush=True)
    command(['docker', 'stop', '--time', '30', moved])

    # --- upgrade from 3.13.7-3, with new ports ---------------------------------
    upgrade_volume = new_volume('upgrade')
    baseline = launch('baseline', registry.CURRENT, upgrade_volume, upgrade_password)
    query = wait_login(baseline, upgrade_password)
    code, _ = query.run('channelcreate channel_name=gate\\spreserved channel_flag_permanent=1')
    assert code == 0
    baseline_state = server_state(query)
    query.close()
    wait_callbacks(mock, 3)
    command(['docker', 'stop', '--time', '30', baseline])
    # A second 3.13.7-3 container on the volume appends a second config.php block.
    again = launch('baseline-again', registry.CURRENT, upgrade_volume, upgrade_password)
    query = wait_login(again, upgrade_password)
    query.close()
    wait_callbacks(mock, 4)
    blocks = out(['docker', 'exec', again, 'cat', '/data/ts3web/config.php']).count('<?php')
    command(['docker', 'stop', '--time', '30', again])
    upgraded = launch('upgraded', image, upgrade_volume, upgrade_password, ports_b)
    query = wait_login(upgraded, upgrade_password, ports_b)
    assert server_state(query) == baseline_state, 'server state changed on upgrade'
    query.close()
    wait_log(upgraded, 'voice port: moved virtual server 1 from UDP %s to UDP %s'
             % (ports_a['VOICE_PORT'], ports_b['VOICE_PORT']))
    check_voice(upgraded, ports_b, old=ports_a)
    check_web(upgraded)
    check_file_port(upgraded, ports_b)
    check_config(upgraded, ports_b)
    wait_callbacks(mock, 5)
    check_processes(upgraded, secret_values)
    check_not_logged(upgraded, secret_values)
    check_not_stored(upgraded, secret_values)
    print('PASS upgrade from 3.13.7-3 with new ports: voice port moved, old port closed, same server, channel, '
          'privilege keys and admin password, config.php %d blocks -> 1, one callback' % blocks, flush=True)

    for record in callbacks(mock):
        assert record['host'] == 'api.cylo.io', record
except Exception as error:
    print('FAIL release gate: ' + type(error).__name__ + ': ' + redact(str(error)), flush=True)
    raise
finally:
    for name in reversed(containers):
        try:
            found = out(['docker', 'inspect', '--format', '{{index .Config.Labels "appbox.release-gate"}}', name]).strip()
            if found != run_id:
                raise RuntimeError('Container cleanup identity mismatch')
            command(['docker', 'rm', '-f', name])
        except Exception as error:
            print('Cleanup requires attention:', name, type(error).__name__, flush=True)
    for name in volumes:
        try:
            found = out(['docker', 'volume', 'inspect', '--format', '{{index .Labels "appbox.release-gate"}}', name]).strip()
            if found != run_id:
                raise RuntimeError('Volume cleanup identity mismatch')
            command(['docker', 'volume', 'rm', name])
        except Exception as error:
            print('Cleanup requires attention:', name, type(error).__name__, flush=True)
    for name in networks:
        try:
            found = out(['docker', 'network', 'inspect', '--format', '{{index .Labels "appbox.release-gate"}}', name]).strip()
            if found != run_id:
                raise RuntimeError('Network cleanup identity mismatch')
            command(['docker', 'network', 'rm', name])
        except Exception as error:
            print('Cleanup requires attention:', name, type(error).__name__, flush=True)
    if work.parent == Path(tempfile.gettempdir()) and work.name.startswith(run_id + '-'):
        shutil.rmtree(work)

registry.require_absent(image)
print('PASS required release gates', flush=True)
