"""Sequential, exact-owner handoff for explicitly pinned role backends."""
from contextlib import ExitStack
from copy import deepcopy
import math
from types import MappingProxyType
from pathlib import Path
import threading
import time

import native_adapter as qwen
import inkling_adapter as inkling
from native_backend import save
from orchestrator.whole_project_limits import WHOLE_PROJECT_TEST_BYTES
from role_routes import validate_opencode_routes

POLICY='qwen-with-hyperinkling-repair-v1'


class Backends:
    def __init__(self,directory,qwen_pin,inkling_pin):
        self.directory=Path(directory)
        self.qwen=qwen.Backend(self.directory/'qwen',qwen_pin)
        self.inkling=inkling.Backend(self.directory/'inkling',inkling_pin)
        self._configure({name: ('inkling' if name == 'repairer' else 'qwen')
                         for name in (*qwen.ROLES, 'reviewer')})

    @classmethod
    def from_pinned(cls, directory, backends, routes):
        """Use already-constructed owners. Construction never activates a model."""
        instance = cls.__new__(cls)
        instance.directory = Path(directory)
        expected_roles = set(qwen.ROLES) | {'reviewer'}
        if "plan_checker" in routes:
            expected_roles.add("plan_checker")
        if (set(routes) != expected_roles or set(routes.values()) != set(backends)
                or len({id(owner) for owner in backends.values()}) != len(backends)):
            raise ValueError('Each backend needs a distinct owner and every role needs a route')
        instance._owners = MappingProxyType(dict(backends))
        instance._pins = {key: owner.pin['model_manifest_sha256'] for key, owner in backends.items()}
        instance._configure(routes)
        return instance

    def _configure(self, routes):
        self.routes = MappingProxyType(dict(routes))
        self.active=None
        self.failed=False
        self.invalid_attempt=False
        self.switches=0
        self._lock=threading.RLock()

    def owners(self):
        if hasattr(self, '_owners'):
            return self._owners
        return {'qwen': self.qwen, 'inkling': self.inkling}

    def __enter__(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        self.stack=ExitStack()
        try:
            for owner in self.owners().values():
                self.stack.enter_context(owner)
        except BaseException:
            self.stack.close()
            raise
        return self

    def acquire(self,role,cancel,deadline=None):
        if role not in self.routes:
            raise ValueError('Unknown model role')
        with self._lock:
            if self.failed:
                raise ValueError('A failed or unresolved GPU handoff cannot be retried')
            alias = self.routes[role]
            target = self.owners()[alias]
            previous = self.active
            started = time.monotonic()
            try:
                if self.active is not None and self.active is not target:
                    receipt=self.active.deactivate()
                    if receipt.get('stopped') is not True or receipt.get('transport_drained') is not True:
                        raise ValueError('Previous model did not settle and release before GPU handoff')
                    self.active=None
                loading = time.monotonic()
                identity=target.activate(cancel,math.inf if deadline is None else deadline)
                finished = time.monotonic()
                if hasattr(self, '_pins') and identity.get('model_manifest_sha256') != self._pins[alias]:
                    target.deactivate()
                    raise ValueError('Activated backend differs from its pinned manifest')
                self.active=target
                self.switches+=1
                save(self.directory/f'route-{self.switches}.json',{
                    'policy':'pinned-role-handoff-v1' if hasattr(self, '_pins') else POLICY,
                    'role':role,'backend':alias,'model':identity['model'],
                    'load_s':finished-loading if previous is not target else 0.0,
                    'swap_s':finished-started if previous is not None and previous is not target else 0.0,
                    'manifest':identity['model_manifest_sha256'],'container_id':target.owner,
                    'recorded_epoch':time.time(),'previous_backend_released':True})
                return identity
            except BaseException:
                self.failed=True
                raise

    def pause(self):
        with self._lock:
            receipts,errors=[],[]
            for backend in self.owners().values():
                try:
                    receipts.append(backend.deactivate())
                except Exception as error:
                    errors.append(error)
            if errors or any(r.get('stopped') is not True or r.get('transport_drained') is not True for r in receipts):
                self.failed=True
                raise ValueError('Both owned models must stop and drain before pause'
                                 if len(receipts)+len(errors)==2 else 'All owned models must stop and drain before pause')
            self.active=None
            return {'stopped':True,'transport_drained':True,'backends':receipts}

    def prepare_attempt(self):
        with self._lock:
            if not self.invalid_attempt:
                return
            self.failed = True
            released = self.pause()
            for owner, receipt in zip(self.owners().values(), released['backends'], strict=True):
                owner.bridge.reopen_after_release(receipt)
            self.failed = False
            self.invalid_attempt = False

    def __exit__(self,*args):
        return self.stack.__exit__(*args)


class ReviewLease:
    def __init__(self,backends):
        self.backends=backends
        owner = backends.owners()[backends.routes['reviewer']]
        self.bridge=owner.bridge
        self.directory=owner.directory

    def activate(self,cancel,deadline):
        return self.backends.acquire('reviewer',cancel,deadline)


class ReviewerProvider(qwen.ReviewerProvider):
    def __init__(self,backends,pin,executable,*,source_bytes):
        self.backends=backends
        super().__init__(None if backends is None else ReviewLease(backends),pin,executable,source_bytes=source_bytes)

    def identity(self):
        return {**super().identity(),'same_model_roles':False,'mixed_model_policy':POLICY,
                'mixed_native_source_sha256':inkling.source_identity()}

    def pause(self,run_id):
        if self.backends is None:
            raise ValueError('Pause requires both owned model lifecycles')
        return self.backends.pause()


def profile(qwen_pin,inkling_pin,executable,*,source_bytes):
    value=qwen.profile(qwen_pin,executable,source_bytes=source_bytes)
    preview=inkling.Backend(Path('__not_executed__'),inkling_pin)
    worker=inkling.Worker(executable,preview.bridge,inkling_pin,
        source_bytes=source_bytes,test_bytes=WHOLE_PROJECT_TEST_BYTES)
    value['roles']['repairer']=inkling.MODEL
    value['whole_project_workers']['repairer']=worker.identity()
    value['whole_project_prompt_tokenizers']['repairer']=inkling.PromptTokenizer(inkling_pin).identity()
    value['backend']=ReviewerProvider(None,qwen_pin,executable,source_bytes=source_bytes).identity()
    validate_opencode_routes(value)
    return deepcopy(value)
