"""OpenCode-only entry point for a dedicated, pinned Strata replay process."""
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sys


COUNT = '/workbench/count'
IDENTITY = '/workbench/identity'
POLICY = 'original-terminal-text-v1'


def install(server):
    # The upstream handler still prepares the schema directive. Only the
    # downstream JSON extraction/serialization is bypassed in this process.
    original_handler = server.make_handler
    server.structured_chunks = lambda chunks, validator: chunks
    structured = ContextVar('structured_replay', default=False)

    def make_handler(svc):
        class Parser(svc.parser_cls):
            # The upstream parser normally trims newlines after reasoning and
            # discards a second line-leading </think> in the visible answer.
            @property
            def lead(self):
                return self._trim_leading and not structured.get()

            @lead.setter
            def lead(self, value):
                self._trim_leading = value

            def _stray_think_at(self):
                return -1 if structured.get() else super()._stray_think_at()

        svc.parser_cls = Parser
        class Handler(original_handler(svc)):
            def _openai(self, req):
                fmt = req.get('response_format')
                token = structured.set(isinstance(fmt, dict) and fmt.get('type') in ('json_object','json_schema'))
                try:
                    return super()._openai(req)
                finally:
                    structured.reset(token)

            def do_GET(self):
                if not self._authorized():
                    return
                if self.path != IDENTITY:
                    return self._json(404, {'error': 'unknown replay route'})
                return self._json(200, {'model': svc.model, 'context': svc.reported_ctx(),
                                        'instance_id': svc.instance_id, 'pid': os.getpid(),
                                        'launch_attestation': getattr(svc, 'launch_attestation', None),
                                        'context_reserve': server.CTX_SLACK, 'policy': POLICY})

            def _post(self):
                if self.path == '/v1/chat/completions':
                    return super()._post()
                if not self._authorized():
                    return
                if self.path != COUNT:
                    return self._json(404, {'error': 'unknown replay route'})
                try:
                    req = svc.with_shared(json.loads(self._body()), 'openai')
                    messages, tools, kwargs = server.openai_to_messages(req)
                    server.require_messages(messages)
                    if server.images_of(messages):
                        raise ValueError('Replay requires text input')
                    if server.tool_choice_of(req.get('tool_choice'))[0] == 'none':
                        tools = None
                    force = svc.force_text(server.forced_call(req.get('tool_choice'), tools))
                    messages, _ = server.prepare_format(req.get('response_format'), messages,
                                                        with_tools=bool(tools))
                    count = len(svc.encode_prompt(messages, tools, kwargs, store=False))
                    if force and (kwargs.get('enable_thinking', True) is False or svc.inkling):
                        count += len(svc.tok.encode(force, parse_special=True))
                    return self._json(200, {'count': count})
                except (TypeError, ValueError) as error:
                    return self._json(400, {'error': str(error)})
        return Handler
    server.make_handler = make_handler


if __name__ == '__main__':
    terminal, events = sys.argv[1:3]
    sys.path.insert(0, str(Path(terminal).resolve(strict=True)))
    from serve import server
    install(server)

    def lifecycle(event, payload):
        with Path(events).open('a', encoding='utf-8') as stream:
            stream.write(json.dumps({'event': event, **payload}) + '\n')

    raise SystemExit(server.main(sys.argv[3:], lifecycle_event=lifecycle))
