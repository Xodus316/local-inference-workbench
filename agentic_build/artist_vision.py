"""Check the owned artist's actual image transport with a tool-free visual challenge."""
import base64
import hashlib
from io import BytesIO
import json
import re
import secrets
import time
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw


def challenge(frames):
    # Sample both ends of the input set (typically a reference and a replay).
    cards, expected = [], []
    samples = [frames[0], frames[-1]] if len(frames) > 1 else frames
    for _, raw in samples:
        code = str(10000 + secrets.randbelow(90000))
        with Image.open(BytesIO(raw)) as original:
            image = original.convert("RGB")
            image.thumbnail((768, 480))
        card = Image.new("RGB", (max(360, image.width), 84 + image.height), "white")
        card.paste(image, (0, 84))
        digits = Image.new("RGB", (38, 14), "white")
        ImageDraw.Draw(digits).text((1, 0), code, fill="black")
        card.paste(digits.resize((228, 84), Image.Resampling.NEAREST))
        buf = BytesIO()
        card.save(buf, format="PNG")
        cards.append(("Image", buf.getvalue()))
        expected.append(code)
    return cards, expected


def read_codes(bridge, timeout):
    prompt = ("[Game art screenshots] Transcribe only the five-digit number in the white header "
              "of each attached image, in attachment order, separated by spaces. Ignore all other text.")
    payload = {"model": bridge.model, "stream": True, "max_tokens": 100, "temperature": 0,
               "messages": [{"role": "user", "content": prompt}]}
    if getattr(bridge, "inline_vision", False):
        # Turbo can still consume reasoning tokens before transcribing the cards.
        payload["max_tokens"] = 2048
        payload["chat_template_kwargs"] = {"enable_thinking": False}
        payload["messages"][0]["content"] = [{"type": "text", "text": prompt}] + [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(raw).decode()}}
            for _, raw in bridge.artist_frames
        ]
    request = Request(bridge.endpoint + "/v1/chat/completions", json.dumps(payload).encode(),
                      {"Authorization": "Bearer " + bridge.api_key, "Content-Type": "application/json"})
    chunks = []
    with urlopen(request, timeout=timeout) as response:
        for line in response:
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                return re.findall(r"\b\d{5}\b", "".join(chunks))
            for choice in json.loads(data).get("choices", []):
                chunks.append(choice["delta"].get("content") or "")
    raise RuntimeError("Incomplete game artist vision check")


def verify(bridge, frames, timeout):
    if not frames:
        raise ValueError("Vision verification requires at least one image")
    started = time.monotonic()
    effort, previous = bridge.sample_effort, bridge.artist_frames
    try:
        bridge.sample_effort = False
        passed = False
        for attempt in (1, 2):
            bridge.artist_frames, expected = challenge(frames)
            actual = read_codes(bridge, max(1, timeout - (time.monotonic() - started)))
            bridge.wait_cleanup()
            passed = actual == expected
            if passed or time.monotonic() - started >= timeout:
                break
        return {"passed": passed, "attempts": attempt, "seconds": round(time.monotonic()-started, 2),
                "inputs": [hashlib.sha256(data).hexdigest() for _, data in frames]}
    finally:
        bridge.sample_effort = effort
        bridge.artist_frames = previous
