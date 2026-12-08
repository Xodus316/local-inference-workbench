"""Exact-process ownership and raw terminal responses for Flash-Next replay."""
from contextlib import closing
from copy import deepcopy
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import secrets
import runpy
import subprocess
import time
from uuid import uuid4

from native_transport import HyperQwenOpenCodeBridge
from orchestrator.ollama import _strict_json
from strata_replay_server import COUNT, IDENTITY, POLICY


REPORT = Path(__file__).resolve().parents[2]/'benchmarks/reports/model-selection-2026-12'


class OriginalTerminalBridge(HyperQwenOpenCodeBridge):
    """Pass the exact structured terminal text to the host validator."""
    def _forward(self, handler, body, result, started):
        body.pop('request_id', None)
        body.pop('reasoning_effort', None)
        effort = self.sample_effort
        body['chat_template_kwargs'] = {'enable_thinking': effort is not False}
        if isinstance(effort, str):
            body['reasoning_effort'] = effort
        result.update(reasoning_effort=effort, context_reserve=self.context_reserve)
        fmt = body.get('response_format') or {}
        self._pieces = [] if fmt.get('type') in ('json_object', 'json_schema') else None
        try:
            yield from super()._forward(handler, body, result, started)
            if self._pieces is not None and result['done_event'] and result['finish_reason'] == 'stop':
                raw = ''.join(self._pieces)
                self.last_terminal = (result['stage'], raw)
                try:
                    malformed = not isinstance(_strict_json(raw), dict)
                except (ValueError, RecursionError):
                    malformed = True
                result.update(terminal_text_sha256=hashlib.sha256(raw.encode()).hexdigest(),
                              malformed_structured_output=malformed)
        finally:
            self._pieces = None

    def _observe_frame(self, frame, result, started):
        response_id = frame.get('id')
        if not response_id or result.setdefault('native_response_id', response_id) != response_id:
            raise ValueError('Native response changed stream identity')
        normalized = {**frame, 'id': 'chatcmpl-' + result['request_id']}
        changed = super()._observe_frame(normalized, result, started)
        if self._pieces is not None and frame['choices']:
            content = frame['choices'][0]['delta'].get('content')
            if content is not None:
                if not isinstance(content, str):
                    raise ValueError('Expected terminal text in the native content delta')
                self._pieces.append(content)
        return changed

    def collect_original(self, collect, stage):
        def wrapped(root, events):
            if not self.last_terminal or self.last_terminal[0] != stage:
                raise ValueError('Missing original native terminal text')
            message_id = events[-1]['part'].get('messageID')
            original = self.last_terminal[1]
            result = []
            for event in events:
                part = event.get('part', {})
                if event['type'] == 'text' and part.get('messageID') == message_id:
                    event = {**event, 'part': {**part, 'text': original}}
                result.append(event)
            return collect(root, result)
        return wrapped


class Bridge(OriginalTerminalBridge):
    context_reserve = 8  # verified against the owned server's CTX_SLACK
    instance_id = None
    launch_attestation = None
    sample_effort = True

    def model_record(self):
        with closing(HTTPConnection('127.0.0.1', self._port, timeout=5)) as connection:
            connection.request('GET', IDENTITY, headers=self._upstream_headers)
            with connection.getresponse() as response:
                if response.status != 200:
                    raise ValueError('Owned Strata identity unavailable')
                actual = json.loads(response.read())
        expected = {'model': self.model, 'context': self.context, 'context_reserve': self.context_reserve,
                    'policy': POLICY, 'instance_id': self.instance_id}
        if self.launch_attestation is not None:
            expected['launch_attestation'] = self.launch_attestation
        if not self.instance_id or any(actual.get(k) != v for k, v in expected.items()):
            raise ValueError('Live Strata instance differs from its replay pin')
        return {'id': self.model, 'object': 'model', 'owned_by': 'strata', 'max_model_len': self.context}

    def _framed_input_tokens(self, body):
        return self._post_tokenizer(COUNT, body)['count']

def file_hash(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


class Backend:
    def __init__(self, directory, pin, *, port):
        self.directory, self.pin, self.port = Path(directory).resolve(), deepcopy(pin), port
        self.model, self.context = pin['model'], pin['context']
        if self.context != 65536 or not 1024 <= port <= 65535:
            raise ValueError('Flash-Next requires the pinned context and a local trial port')
        self.secret = secrets.token_urlsafe(32)
        self.bridge = Bridge(f'http://127.0.0.1:{port}', self.secret, model=self.model, context=self.context,
                             directory=self.directory/'requests', backend_identity=self.pin)
        self.bridge._identity['name'] = 'strata'
        self.process = self.owner = None

    def __enter__(self):
        checkout = Path(self.pin['checkout']).resolve(strict=True)
        git = ['git', '-c', 'safe.directory='+checkout.as_posix(), '-C', str(checkout)]
        if (subprocess.check_output([*git, 'rev-parse', 'HEAD'], text=True).strip() !=
                '8db8753d55850a1e36cf61db19faf8f08fa90f30' or
                subprocess.check_output([*git, 'status', '--porcelain', '--', 'terminal'])):
            raise ValueError('Strata checkout differs from the campaign pin')
        config = Path(self.pin['config']).resolve(strict=True)
        if file_hash(config) != self.pin['config_sha256']:
            raise ValueError('Strata launch configuration changed')
        cfg = json.loads(config.read_bytes())
        if (cfg['model_name'] != self.model or cfg.get('reasoning_close_retry') or
                file_hash(cfg['exe']) != '14be4058eabdffdc9f3ef3b088784a1d239ca9fe5208bc4c5646cff3e4dff2e5'):
            raise ValueError('Strata model, engine or recovery settings differ from the campaign pin')
        verify_model_files(self.pin, cfg)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.bridge.__enter__()
        return self

    def activate(self, cancel, deadline):
        if cancel.is_set() or time.monotonic() >= deadline:
            raise InterruptedError('Strata activation cancelled before launch')
        if self.process is None:
            self.launch = self.directory / uuid4().hex
            self.launch.mkdir()
            cmd = [self.pin['python'], '-I', str(Path(__file__).with_name('strata_replay_server.py').resolve()),
                   str(Path(self.pin['checkout']).resolve()/'terminal'), str(self.launch/'events.jsonl'),
                   '--engine', 'strata', '--config', str(Path(self.pin['config']).resolve()),
                   '--port', str(self.port), '--host', '127.0.0.1', '--owner-fd', '0', '--offline',
                   '--parallel', '1', '--no-fit-max-tokens', '--shutdown-timeout', '30',
                   '--ready-file', str(self.launch/'ready.json')]
            key = secrets.token_bytes(32)
            signer = runpy.run_path(str(Path(self.pin['checkout'])/'terminal/serve/launch_identity.py'))['attestation']
            self.bridge.launch_attestation = signer(key, Path(self.pin['config']).read_bytes(), cmd[5:])
            with (self.launch/'server.log').open('xb') as log:
                self.process = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=log, stderr=log,
                    env={**os.environ, 'STRATA_API_KEY': self.secret, 'STRATA_TOOL_MARKUP_RETRY': '0',
                         'STRATA_OWNER_ATTEST_KEY':key.hex()},
                    start_new_session=os.name != 'nt', creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            ready = self.launch/'ready.json'
            deadline = min(deadline, time.monotonic()+1200)
            while not ready.exists():
                if self.process.poll() is not None or cancel.is_set() or time.monotonic() >= deadline:
                    raise RuntimeError('Owned Strata process did not become ready')
                time.sleep(.1)
            record = json.loads(ready.read_bytes())
            if (record['bound_host'], record['bound_port'], record['model_id'], record['model_state']) != (
                    '127.0.0.1', self.port, self.model, 'ready'):
                raise ValueError('Strata ready record differs from the launch request')
            self.owner = self.bridge.instance_id = record['instance_id']
        if self.process.poll() is not None:
            raise RuntimeError('Owned Strata process exited')
        return self.bridge.resident()

    def deactivate(self):
        try:
            self.bridge.wait_cleanup()
        finally:
            if self.process is not None:
                self.process.stdin.close()  # EOF on this instance's private owner pipe
                status = self.process.wait(timeout=80)
                event_log = self.launch/'events.jsonl'
                if not self.owner and not event_log.exists():
                    self.process = None
                    return {'stopped':True,'transport_drained':True,'never_ready':True}
                events = [json.loads(line) for line in event_log.read_bytes().splitlines()]
                stopped = events[-1] if events else {}
                if (status != 0 or not self.owner or stopped.get('instance_id') != self.owner
                        or stopped.get('event') != 'stopped' or stopped.get('drained') is not True
                        or stopped.get('cancelled_requests') != 0):
                    raise RuntimeError('Strata did not confirm a drained stop for the owned instance')
                self.process = self.bridge.instance_id = None
        return {'stopped': True, 'transport_drained': True, 'instance_id': self.owner}

    def __exit__(self, *exc):
        try:
            self.deactivate()
        finally:
            self.bridge.__exit__(*exc)


def verify_model_files(pin, cfg):
    args = cfg['args']
    def argument(key):
        if args.count(key) != 1:
            raise ValueError('Missing or ambiguous Strata launch option '+key)
        return args[args.index(key)+1]

    first = Path(argument('--native')).resolve(strict=True)
    pack = Path(argument('--pack')).resolve(strict=True)
    if (argument('--max-context') != str(pin['context']) or
            Path(cfg['tokenizer']).resolve(strict=True) != pack/'tokenizer'):
        raise ValueError('Strata pack context or tokenizer differs from the model pin')
    packages = json.loads((REPORT/'model-inventory.json').read_bytes())['packages_verified']
    manifest, = [p for p in packages if p['package'].startswith('flash-next/') and
                 p['file_inventory_sha256'] == pin['model_manifest_sha256']]
    weights = {first.parent/f['name']: f['sha256'] for f in manifest['files']}
    if first != next(iter(weights)):
        raise ValueError('Strata must start from the first verified GGUF shard')
    expected = {p.resolve(strict=True) for p in pack.rglob('*') if p.is_file()} | set(weights)
    if '--expert-profile' in args:
        expected.add(Path(argument('--expert-profile')).resolve(strict=True))
    inventory = {Path(f['path']).resolve(strict=True):f['sha256'] for f in pin['files']}
    if (set(inventory) != expected or any(inventory.get(p) != h for p,h in weights.items()) or
            any(file_hash(p) != h for p,h in inventory.items())):
        raise ValueError('Strata pack, tokenizer or weights differ from the verified model files')
