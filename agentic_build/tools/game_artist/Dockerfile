ARG GAME_BASE
FROM ${GAME_BASE}
RUN if ! command -v blender >/dev/null || ! python3 -c 'import PIL' 2>/dev/null; then \
      if command -v apt-get >/dev/null; then apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends blender python3-pil && apt-get clean; \
      elif command -v apk >/dev/null; then apk add --no-cache blender py3-pillow; \
      else echo 'Include Blender and Python Pillow in the configured game image' >&2 && exit 1; fi; fi && blender --version && python3 -c 'import PIL'
