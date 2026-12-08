"""Owned llama-server lifecycle and loopback OpenCode transport for GGUF roles."""
from copy import deepcopy
import hashlib
from http.client import HTTPConnection
import math
from pathlib import Path
import re
from typing import Literal

from native_backend import OwnedBackend, _remaining, docker_command
from native_transport import HyperQwenOpenCodeBridge
from orchestrator.config import LlamaCppBackend, LlamaCppIdentity
from orchestrator.llama_cpp import LlamaCppClient, LlamaCppError
from orchestrator.store import digest


HOST_NGRAM_ARGS = ('--device','CUDA0','--override-tensor',
                   '^per_layer_token_embd.weight$=CPU,^token_embd.weight$=CUDA0',
                   '--flash-attn','on','--load-mode','mmap','--lazy-mode','on')


class HostNgramIdentity(LlamaCppIdentity):
    """Deployment identity for the scored owner's single lazy host tensor."""
    memory_mode: Literal['host_ngram_table']


def deployment_identity(pin):
    schema = HostNgramIdentity if pin.get('gpu_placement')=='host-ngram-table' else LlamaCppIdentity
    return schema.model_validate(pin['identity'])


def gpu_placement(log, *, model_count=1, host_ngram_shard_bytes=None):
    """Check allocations reported by the pinned server for this container start."""
    layers = [(int(loaded), int(total)) for loaded, total in
              re.findall(r'offloaded (\d+)/(\d+) layers to GPU', log)]
    if len(layers) < model_count or any(loaded != total or total < 1 for loaded, total in layers):
        raise ValueError('llama-server did not confirm all model layers on GPU')
    buffers = []
    host_model_mib = 0.0
    if host_ngram_shard_bytes is not None:
        lazy = re.findall(r'tensor (\S+) \(size = (\d+) MiB\) lazy read enabled', log)
        if len(lazy)!=1 or lazy[0][0]!='per_layer_token_embd.weight':
            raise ValueError('Expected the original n-gram table as the only lazy tensor')
        table_mib = int(lazy[0][1])
        if not 0 <= host_ngram_shard_bytes - table_mib*1024**2 < 2*1024**2:
            raise ValueError('Lazy table size differs from its pinned GGUF shard')
        if re.search(r'layer\s+\d+ assigned to device (?!CUDA0\b)', log):
            raise ValueError('A transformer layer was assigned outside CUDA0')
    for line in log.splitlines():
        if not re.search(r'\b(?:model|KV|RS) buffer size\b', line):
            continue
        match = re.search(r'(\S+)\s+(model|KV|RS) buffer size\s*=\s*(\d+(?:\.\d+)?) MiB\s*$', line)
        if match and host_ngram_shard_bytes is not None and match[1] in ('CPU','CPU_Mapped') and match[2]=='model':
            host_model_mib += float(match[3])
        elif not match or match[1] != 'CUDA0':
            raise ValueError('llama-server reported non-CUDA0 or unrecognized model or cache placement')
        buffers.append({'kind':match[2], 'device':match[1], 'mib':float(match[3])})
    for kind in ('model', 'KV'):
        if not any(b['kind'] == kind and b['device']=='CUDA0' and b['mib'] > 0 for b in buffers):
            raise ValueError('llama-server did not confirm a positive GPU '+kind+' allocation')
    result = {'layers':layers, 'buffers':buffers, 'log_text_sha256':hashlib.sha256(log.encode()).hexdigest()}
    if host_ngram_shard_bytes is not None:
        if host_model_mib and abs(host_model_mib - host_ngram_shard_bytes/1024**2)>0.02:
            raise ValueError('Host model allocation differs from the n-gram table')
        result['lazy_host_table'] = {'tensor':lazy[0][0], 'whole_mib':table_mib, 'shard_bytes':host_ngram_shard_bytes}
    return result


class Bridge(HyperQwenOpenCodeBridge):
    def __init__(self, url, key, *, model, context, directory, backend_identity):
        super().__init__(url, key, model=model, context=context, directory=directory,
                         backend_identity=backend_identity)
        self.thinking = backend_identity['thinking']
        self.template_effort = backend_identity.get('template_reasoning_effort')
        self._identity.update(name='llama-cpp', reasoning_effort=self.template_effort)
        config = LlamaCppBackend(url=url, identity=deployment_identity(backend_identity))
        class AuthenticatedClient(LlamaCppClient):
            def _headers(self, accept='application/json'):
                return {'Accept': accept, 'Content-Type':'application/json', 'Authorization':'Bearer '+key}
        self.client = AuthenticatedClient(config)

    def model_record(self):
        connection = HTTPConnection('127.0.0.1', self._port, timeout=2)
        try:
            connection.request('GET', '/health', headers=self._upstream_headers)
            with connection.getresponse() as response:
                if response.status == 503:
                    raise ConnectionError('llama-server is loading')
                if response.status != 200:
                    raise ValueError('Unexpected llama-server health response')
        finally:
            connection.close()
        try:
            observed = self.client.identity()
        except LlamaCppError as error:
            raise ValueError('Live llama-server identity differs from the pinned deployment') from error
        return {'id': observed['model'], 'object':'model', 'owned_by':'llama.cpp',
                'max_model_len':observed['context']}

    def _forward(self, handler, body, result, started):
        body.pop('request_id', None)
        body.pop('reasoning_effort', None)
        body['chat_template_kwargs'] = {'enable_thinking': self.thinking}
        if self.template_effort:
            body['chat_template_kwargs']['reasoning_effort'] = self.template_effort
        result.update(reasoning_effort=self.template_effort, thinking=self.thinking)
        return super()._forward(handler, body, result, started)

    def _framed_input_tokens(self, body):
        template = {key:body[key] for key in ('messages','tools','chat_template_kwargs') if key in body}
        prompt = self._post_tokenizer('/apply-template', template)['prompt']
        tokens = self._post_tokenizer('/tokenize', {'content':prompt, 'add_special':True,
                                                     'parse_special':True})['tokens']
        return len(tokens)

    def _observe_frame(self, frame, result, started):
        # llama-server assigns its own stream ID. Bind it on the first frame
        # of this single authenticated upstream connection and check every frame.
        native_id = frame.get('id') if isinstance(frame,dict) else None
        if (not isinstance(native_id,str) or not native_id
                or result.setdefault('native_response_id',native_id) != native_id):
            raise ValueError('llama-server completion changed stream identity')
        normalized = {**frame, 'id':'chatcmpl-'+result['request_id']}
        changed = super()._observe_frame(normalized,result,started)
        timings = frame.get('timings')
        if isinstance(timings,dict):
            rate = timings.get('predicted_per_second')
            if type(rate) in (int,float) and math.isfinite(rate) and rate>0:
                result.setdefault('server_metrics',{})['tokens_per_second'] = rate
        if changed:
            frame['choices'] = normalized['choices']
        return changed


class Backend(OwnedBackend):
    key_env = 'LLAMA_API_KEY'
    launch_profile = {}

    def __init__(self, directory, pin, *, port=18081):
        super().__init__(directory, pin, port=port)
        identity = self.pin['identity']
        self.model, self.context = identity['model'], identity['context']
        self.image = self.pin['image']
        self.mounts = tuple(f"type=bind,source={f['path']},target=/weights/{f['name']},readonly"
                            for f in self.pin['weights'])
        self.start_command = ('--host','0.0.0.0','--port',str(port),'--model','/weights/'+self.pin['weights'][0]['name'],
            '--alias',self.model,'--ctx-size',str(self.context),'--parallel','1','--slots','--jinja',
            '--n-gpu-layers','all','--fit','off','--no-context-shift','--n-predict','-1',
            '--cache-type-k',identity['cache_type_k'],'--cache-type-v',identity['cache_type_v'],'-lv','5')
        if identity['speculative_mode']=='draft-mtp':
            self.start_command += ('--spec-type','draft-mtp','--spec-draft-model','/weights/'+self.pin['draft_name'],
                                   '--spec-draft-ngl','all')
        if self.pin.get('gpu_placement') == 'host-ngram-table':
            self.start_command += HOST_NGRAM_ARGS
        elif self.pin.get('gpu_placement'):
            self.start_command += ('--device','CUDA0','--override-tensor','token_embd.weight=CUDA0',
                                   '--flash-attn','on')
            if self.pin['gpu_placement'] == 'cuda0-target-and-draft-embeddings':
                self.start_command += ('--spec-draft-override-tensor','token_embd.weight=CUDA0')

    @staticmethod
    def validate_pin(pin):
        value = deepcopy(pin)
        if 'gpu_placement' in value and value['gpu_placement'] not in ('cuda0-token-embedding','cuda0-target-and-draft-embeddings','host-ngram-table'):
            raise ValueError('Unknown pinned llama-server GPU placement profile')
        identity = deployment_identity(value)
        if value.get('gpu_placement') == 'cuda0-target-and-draft-embeddings' and identity.speculative_mode!='draft-mtp':
            raise ValueError('Draft embedding placement requires a pinned MTP draft')
        value['identity'] = identity.model_dump()
        host_table = value.get('gpu_placement') == 'host-ngram-table'
        if 'template_reasoning_effort' in value and (value['template_reasoning_effort']!='high' or value['thinking'] is not True):
            raise ValueError('Explicit GGUF reasoning effort requires high thinking')
        if host_table and (identity.speculative_mode!='none' or len(value['weights'])!=2):
            raise ValueError('Host n-gram placement requires two pinned shards and no speculative model')
        if (not re.fullmatch(r'[^\s@]+@sha256:[a-f0-9]{64}', value['image'])
                or type(value['thinking']) is not bool
                or identity.memory_mode!=('host_ngram_table' if host_table else 'fully_gpu')):
            raise ValueError('Require a digest-pinned llama-server image, thinking setting and GPU placement')
        files = value['weights']
        if not files or len({f['name'] for f in files}) != len(files):
            raise ValueError('Require distinct pinned GGUF files')
        draft = value.get('draft_name')
        if identity.speculative_mode=='draft-mtp':
            if draft not in {f['name'] for f in files[1:]}:
                raise ValueError('The MTP draft must be a separately pinned GGUF weight')
        elif draft is not None:
            raise ValueError('A draft GGUF requires an explicit speculative mode')
        manifest=[]
        for f in files:
            path = Path(f['path'])
            if (not path.is_absolute() or ',' in str(path) or not re.fullmatch(r'[\w.-]+\.gguf',f['name'])
                    or not re.fullmatch(r'[a-f0-9]{64}',f['sha256']) or type(f['size_bytes'])!=int
                    or f['size_bytes']<1):
                raise ValueError('Invalid GGUF weight pin')
            manifest.append({k:f[k] for k in ('name','size_bytes','sha256')})
        if digest({'files':sorted(manifest,key=lambda f:f['name'])}) != identity.model_manifest_sha256:
            raise ValueError('GGUF manifest differs from the operator-verified identity')
        value['model_manifest_sha256'] = identity.model_manifest_sha256
        return value

    def __enter__(self):
        for file in self.pin['weights']:
            path = Path(file['path'])
            if path.stat().st_size != file['size_bytes']:
                raise ValueError('GGUF size differs from the pinned manifest')
            with path.open('rb') as stream:
                if hashlib.file_digest(stream,'sha256').hexdigest()!=file['sha256']:
                    raise ValueError('GGUF content differs from the pinned manifest')
        return super().__enter__()

    def _make_bridge(self, *args, **kwargs):
        return Bridge(*args, **kwargs)

    def _activation_details(self, cancel, deadline):
        started = self._state().get('StartedAt')
        if not started:
            raise ValueError('Missing start time for the owned llama-server')
        log = docker_command('logs', '--since', started, self.owner, timeout=min(15, _remaining(cancel, deadline)))
        if log.returncode:
            raise ValueError('Unable to read the owned llama-server placement evidence')
        count = 2 if self.pin['identity']['speculative_mode'] == 'draft-mtp' else 1
        shard = self.pin['weights'][1]['size_bytes'] if self.pin.get('gpu_placement')=='host-ngram-table' else None
        return {'gpu_placement':gpu_placement(log.stdout+'\n'+log.stderr, model_count=count, host_ngram_shard_bytes=shard)}

    def _drain_error(self):
        error = super()._drain_error()
        if error is None and self._active:
            try:
                self.bridge.client.confirm_idle()
            except (OSError, ValueError, LlamaCppError) as problem:
                return problem
        return error
