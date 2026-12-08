# Agent and gate image for the browser Snake example.
#
# The Snake verifier image carries the private held-out evaluator in /opt/evaluation. Agents can read anything in
# their image, and in snake-2 the implementer spent its whole budget reading and reverse-engineering that
# evaluator. This image keeps the toolchain (Python 3.12, Node, Chromium and the Node Playwright package in
# /opt/browser) and removes the evaluator. The example config lists /opt/evaluation in sandbox.must_not_exist,
# so the host refuses to run if it is present.
#
# Build (the base tag is the pinned verifier, sha256:54bf5f72...):
#   docker build -f agentic_build/examples/snake-agent.Dockerfile -t agentic-build/snake-agent:20261125-v3 .
FROM snake-browser-verifier:20261125-v3
USER root
RUN rm -rf /opt/evaluation
ENV NODE_PATH=/opt/browser/node_modules
ENTRYPOINT []
CMD ["sh"]
