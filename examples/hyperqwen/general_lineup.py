"""Hardware owners and role assignments for pinned Agentic Build runs."""
import inkling_adapter
import llama_cpp_backend
import native_adapter
import qwen4_opt_backend
import seal2_backend
from mixed_models import Backends
from native_backend import PROFILE, _validated_pin
from native_transport import CHAT, TOKEN_CAPS, HyperQwenBridgeError, HyperQwenOpenCodeBridge


class SampleBridge(HyperQwenOpenCodeBridge):
    def _forward(self, handler, body, result, started):
        effort = self.sample_effort
        template = {'enable_thinking':effort is not False}
        if isinstance(effort,str):
            template['reasoning_effort'] = body['reasoning_effort'] = effort
        else:
            body.pop('reasoning_effort',None)
        body['chat_template_kwargs'] = template
        result['reasoning_effort'] = effort
        return super()._forward(handler,body,result,started)


RENDER_PROFILE = {**PROFILE, 'EXTRA_ARGS':PROFILE['EXTRA_ARGS']+' --enable-scale-out'}


class RenderedQwenBridge(SampleBridge):
    def _framed_input_tokens(self, body):
        # Rendering uses the full chat/tool protocol and never dispatches generation.
        request = {key:value for key,value in body.items() if key not in TOKEN_CAPS}
        request['max_tokens'] = 1
        rendered = self._post_tokenizer(CHAT+'/render',request)
        ids = rendered.get('token_ids') if isinstance(rendered,dict) else None
        if not isinstance(ids,list) or not ids or any(type(i) is not int or i<0 for i in ids):
            raise HyperQwenBridgeError('Chat renderer returned no valid prompt token IDs')
        return len(ids)


class QwenOwner(native_adapter.Backend):
    def __init__(self, directory, pin, *, port=18031):
        super().__init__(directory,pin,port=port)
        self.launch_profile = self.pin['settings']

    @staticmethod
    def validate_pin(pin):
        if isinstance(pin,dict) and pin.get('settings') == RENDER_PROFILE:
            return _validated_pin(pin,profile=RENDER_PROFILE)
        return _validated_pin(pin)

    def _make_bridge(self,*args,**kwargs):
        transport = RenderedQwenBridge if self.launch_profile == RENDER_PROFILE else SampleBridge
        return transport(*args,**kwargs)


class InklingOwner(inkling_adapter.Backend):
    def _make_bridge(self,*args,**kwargs):
        bridge = SampleBridge(*args,**kwargs)
        bridge._identity.update(name='hyperinkling-vllm',served_aliases=[self.model,'local'])
        return bridge


POLICY = "general-finalists-v2"
LEGACY_POLICY = "general-finalists-v1"
ROUTES = {"planner": "hyperqwen", "plan_checker": "gemma31-iq4", "implementer": "hyperinkling",
          "test_author": "hyperqwen", "repairer": "seal2", "reviewer": "seal2"}
ROUTES_BY_POLICY = {POLICY: ROUTES, LEGACY_POLICY: {**ROUTES, "repairer": "qwen4-opt", "reviewer": "qwen4-opt"}}
KINDS = {"hyperqwen": "hyperqwen", "gemma31-iq4": "llama-cpp", "hyperinkling": "hyperinkling",
         "qwen4-opt": "strata-qwen4-opt", "seal2": "seal2"}
EFFORT = {"hyperqwen": "medium", "gemma31-iq4": "medium", "hyperinkling": "high", "qwen4-opt": "high", "seal2": "high"}
BACKENDS = {
    "hyperqwen": QwenOwner, "hyperinkling": InklingOwner, "llama-cpp": llama_cpp_backend.Backend,
    "strata-qwen4-opt": qwen4_opt_backend.Backend, "seal2": seal2_backend.Backend,
}


class Lineup:
    def __init__(self, pin, directory):
        self.policy = pin["policy"]
        self.routes = ROUTES_BY_POLICY.get(self.policy, {})
        if not self.routes or set(pin["models"]) != set(self.routes.values()):
            raise ValueError("Incomplete General lineup")
        self.models = pin["models"]
        owners = {}
        for alias, arm in self.models.items():
            if arm["backend"] != KINDS[alias]:
                raise ValueError("Wrong backend for " + alias)
            if arm["reasoning"] != EFFORT[alias] or (alias == "gemma31-iq4" and arm["pin"]["thinking"] is not True):
                raise ValueError("Unexpected General reasoning setting for " + alias)
            factory = BACKENDS[arm["backend"]]
            owner = factory(directory/alias, arm["pin"], port=arm["port"])
            if (owner.model, owner.context, owner.pin["model_manifest_sha256"]) != (
                    arm["model"], arm["context"], arm["package_sha256"]):
                raise ValueError("General backend identity differs from its pinned package")
            owners[alias] = owner
        if len({arm["port"] for arm in self.models.values()}) != len(owners):
            raise ValueError("Each General backend needs a distinct port")
        self.group = Backends.from_pinned(directory, owners, self.routes)
