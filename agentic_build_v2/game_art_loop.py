"""Phase 4 game-art capture, Blender geometry/IoU verification, reference staging, and multimodal critique helpers.

Reuses the proven host tools from `agentic_build` (`game_capture.cjs`, `game_geometry.py`,
`game_surface.py`, `game_fit.py`, `game_evidence.py`) while running visual critique natively on
the active v2 multimodal model (zero extra GPU swaps) with an optional Ollama vision fallback.
"""
from __future__ import annotations

import base64
import hashlib
import html as _html
import io
import json
import math
import os
import re
import shutil
from types import SimpleNamespace
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw

from agentic_build import game_fit
from agentic_build.game_evidence import check_png
from agentic_build.game_review import mockup as extract_svg_from_spec

V1_TOOLS_DIR = Path(__file__).resolve().parents[1] / "agentic_build" / "tools"
ART_LOCK_FILE = "game-art.lock.json"
VISUAL_EXTS = {".png", ".jpg", ".jpeg", ".svg", ".webp", ".avif", ".gif", ".glb", ".gltf", ".ktx2", ".obj"}


class ArtCaptureError(RuntimeError):
    """Raised when deterministic screenshot capture or replay input fails."""


def extract_svg_mockup(spec_md: str, explicit_svg: str | None = None) -> str | None:
    if explicit_svg and explicit_svg.strip():
        candidate = extract_svg_from_spec(f"```svg\n{explicit_svg.strip()}\n```")
        if candidate:
            return candidate
    return extract_svg_from_spec(spec_md)


def retain_png(run_dir: Path, phase: str, name: str, label: str, data: bytes) -> dict[str, Any]:
    check_png(data)
    target = run_dir / "visual-evidence" / phase / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return {
        "path": target.relative_to(run_dir).as_posix(),
        "label": label,
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def stage_configured_references(run_dir: Path, raw_refs: list[dict[str, str]]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_refs[:3], 1):
        label = str(item.get("label") or f"Reference {idx}")[:120]
        raw_bytes: bytes | None = None
        if item.get("png_base64"):
            raw_bytes = base64.b64decode(item["png_base64"])
        elif item.get("path"):
            p = Path(item["path"])
            if p.is_file():
                with Image.open(p) as img:
                    buf = io.BytesIO()
                    img.convert("RGB").save(buf, format="PNG")
                    raw_bytes = buf.getvalue()
        if raw_bytes:
            records.append(retain_png(run_dir, "planning", f"reference-{idx}.png", label, raw_bytes))
    return records


def default_browser_replay(workspace: Path) -> dict[str, Any]:
    entry = "web/index.html"
    if not (workspace / entry).is_file():
        htmls = sorted(
            p.relative_to(workspace).as_posix()
            for p in workspace.rglob("*.html")
            if ".agentic" not in p.parts and ".git" not in p.parts
        )
        if htmls:
            entry = htmls[0]
    return {
        "entry": entry,
        "shots": [
            {"label": "Opening", "actions": [{"kind": "wait", "ms": 700}]},
            {"label": "Elapsed time", "actions": [{"kind": "wait", "ms": 1150}]},
            {
                "label": "Follow-up",
                "actions": [
                    {"kind": "wait", "ms": 1200},
                ],
            },
        ],
    }


def normalize_replay(raw: dict[str, Any] | None, workspace: Path) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return default_browser_replay(workspace)
    entry = str(raw.get("entry") or "").strip().lstrip("./")
    if not entry or not (workspace / entry).is_file():
        return default_browser_replay(workspace)
    raw_shots = raw.get("shots")
    if not isinstance(raw_shots, list) or len(raw_shots) != 3:
        return default_browser_replay(workspace)
    valid_kinds = {"wait", "click", "left", "right", "key"}
    shots = []
    for idx, s in enumerate(raw_shots, 1):
        if not isinstance(s, dict):
            return default_browser_replay(workspace)
        label = str(s.get("label") or f"Shot {idx}")[:60]
        actions = []
        for a in (s.get("actions") or [])[:8]:
            if not isinstance(a, dict):
                continue
            kind = a.get("kind") or a.get("type")
            if kind not in valid_kinds:
                continue
            if kind == "wait":
                ms = max(16, min(8000, int(a.get("ms") or 300)))
                actions.append({"kind": "wait", "ms": ms})
            elif kind in {"click", "key"}:
                val = str(a.get("value") or "").strip()
                if val:
                    actions.append({"kind": kind, "value": val})
            else:
                x = max(1, min(1439, int(a.get("x") or 720)))
                y = max(1, min(899, int(a.get("y") or 450)))
                actions.append({"kind": kind, "x": x, "y": y})
        if not actions:
            actions = [{"kind": "wait", "ms": 500}]
        shots.append({"label": label, "actions": actions})
    return {"entry": entry, "shots": shots}


def _install_capture_script(workspace: Path) -> None:
    in_dir = workspace / ".agentic" / "in"
    out_dir = workspace / ".agentic" / "out"
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(V1_TOOLS_DIR / "game_capture.cjs", in_dir / "game_capture.cjs")


def capture_mockup(run_dir: Path, workspace: Path, runner: Any, svg_text: str, timeout: int = 120) -> dict[str, Any] | None:
    _install_capture_script(workspace)
    (workspace / ".agentic" / "in" / "replay.json").write_text(json.dumps({"mockup": svg_text}), encoding="utf-8")
    out_png = workspace / ".agentic" / "out" / "plan.png"
    out_png.unlink(missing_ok=True)
    res = runner.run("node .agentic/in/game_capture.cjs", workspace, timeout)
    if not res.passed or not out_png.is_file():
        return None
    try:
        with Image.open(out_png) as image:
            if image.convert("RGB").getcolors(maxcolors=1) is not None:
                return None
        return retain_png(run_dir, "planning", "plan.png", "Planning mockup", out_png.read_bytes())
    except Exception:
        return None


def _motion_strip(run_dir: Path, phase: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    frames = []
    strip = Image.new("RGB", (4 * 360, 2 * 250), "#141923")
    draw = ImageDraw.Draw(strip)
    for idx, rec in enumerate(records):
        with Image.open(run_dir / rec["path"]) as src:
            frame = src.convert("RGB")
        frames.append(frame)
        preview = frame.copy()
        preview.thumbnail((360, 225))
        x, y = (idx % 4) * 360, (idx // 4) * 250
        strip.paste(preview, (x, y + 20))
        draw.text((x + 4, y + 3), f"{idx * 150} ms", fill="white")
    folder = run_dir / "visual-evidence" / phase
    frames[0].save(folder / "motion.webp", save_all=True, append_images=frames[1:], duration=150, loop=0)
    buf = io.BytesIO()
    strip.save(buf, format="PNG")
    rec = retain_png(run_dir, phase, "motion-strip.png", "Action sequence, 0 to 900 ms", buf.getvalue())
    rec["animation"] = (folder / "motion.webp").relative_to(run_dir).as_posix()
    rec["frames"] = records
    return rec


def _safe_local_file(root: Path, rel: Any) -> Path | None:
    if not isinstance(rel, str) or not rel or any(c in rel for c in "\\:") or any(
        part.startswith(".") or not part for part in rel.split("/")
    ):
        return None
    target = (root / rel).resolve()
    if not target.is_relative_to(root.resolve()) or not target.is_file():
        return None
    return target


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify_blender_geometry(
    workspace: Path,
    runner: Any,
    shapes: dict[str, str],
    artist_image: str | None,
    timeout: int,
) -> dict[str, str]:
    hashes: dict[str, str] = {}
    blend_models: dict[str, str] = {}
    for key, rel in shapes.items():
        path = _safe_local_file(workspace, rel)
        if not path:
            continue
        if path.suffix.lower() == ".blend":
            blend_models[key] = rel
    if blend_models:
        in_dir = workspace / ".agentic" / "in"
        out_file = workspace / ".agentic" / "out" / "geometry-result.json"
        in_dir.mkdir(parents=True, exist_ok=True)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        (in_dir / "geometry-input.json").write_text(json.dumps(blend_models), encoding="utf-8")
        shutil.copyfile(V1_TOOLS_DIR / "game_geometry.py", in_dir / "game_geometry.py")
        out_file.unlink(missing_ok=True)
        cmd = "blender --background --disable-autoexec --python-exit-code 1 --python .agentic/in/game_geometry.py"
        res = runner.run(cmd, workspace, timeout, image_override=artist_image)
        if res.passed and out_file.is_file():
            try:
                verified = json.loads(out_file.read_text(encoding="utf-8"))
                if isinstance(verified, dict):
                    for k, v in verified.items():
                        if isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v):
                            hashes[k] = v
            except Exception:
                pass
    return hashes


def _collect_art_checkpoint(
    run_dir: Path,
    workspace: Path,
    runner: Any,
    phase: str,
    *,
    artist_image: str | None = None,
    timeout: int = 120,
) -> dict[str, Any]:
    """Read game-art.json, .agentic/out/art-usage.json, Blender geometry hashes, and silhouette IoU."""
    manifest_path = workspace / "game-art.json"
    spec: dict[str, Any] = {}
    if manifest_path.is_file():
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                spec = raw
        except Exception:
            spec = {}

    usage_path = workspace / ".agentic" / "out" / "art-usage.json"
    seen: dict[str, Any] = {}
    if usage_path.is_file():
        try:
            raw_seen = json.loads(usage_path.read_text(encoding="utf-8"))
            if isinstance(raw_seen, dict):
                seen = raw_seen
        except Exception:
            seen = {}

    assets_result: dict[str, Any] = {}
    declared_assets = spec.get("assets") if isinstance(spec.get("assets"), dict) else {}
    for key, rel in declared_assets.items():
        if not isinstance(rel, str):
            continue
        local_p = _safe_local_file(workspace, rel)
        if not local_p:
            continue
        row = seen.get(rel) if isinstance(seen.get(rel), dict) else {}
        digest = _file_sha256(local_p)
        loaded = row.get("sha256") == digest
        assets_result[key] = {
            "file": rel,
            "sha256": digest,
            "drawn": loaded and row.get("drawn") is True,
            "loaded": loaded,
        }

    shapes = spec.get("geometry") if isinstance(spec.get("geometry"), dict) else {}
    geometry = _verify_blender_geometry(workspace, runner, shapes, artist_image, timeout)

    studies: list[dict[str, Any]] = []
    fit_scores: dict[str, Any] = {}
    out_dir = run_dir / "visual-evidence" / phase
    out_dir.mkdir(parents=True, exist_ok=True)
    for item in (spec.get("studies") if isinstance(spec.get("studies"), list) else [])[:6]:
        if not isinstance(item, dict) or not isinstance(item.get("label"), str):
            continue
        study_p = _safe_local_file(workspace, item.get("path"))
        if not study_p or study_p.stat().st_size > 4_000_000:
            continue
        data = study_p.read_bytes()
        try:
            check_png(data)
        except ValueError:
            continue
        rec = retain_png(run_dir, phase, f"study-{len(studies) + 1}.png", item["label"][:120], data)
        rec["source"] = item.get("source")
        studies.append(rec)

        ref_m = _safe_local_file(workspace, item.get("reference_mask"))
        ren_m = _safe_local_file(workspace, item.get("render_mask"))
        if ref_m and ren_m and ref_m.stat().st_size <= 4_000_000 and ren_m.stat().st_size <= 4_000_000:
            try:
                fit_scores[item["label"]] = game_fit.compare(ref_m.read_bytes(), ren_m.read_bytes())
            except Exception:
                pass

    record = {
        "assets": assets_result,
        "geometry": geometry,
        "studies": studies,
        "fit": fit_scores,
        "weakest_iou": game_fit.weakest(fit_scores),
    }
    return record


def validate_art_checkpoint(
    art_record: dict[str, Any] | None,
    *,
    require_modeled: bool = False,
    subjects: list[str] | None = None,
    prior_geometry: dict[str, str] | None = None,
    lock_geometry: bool = False,
    require_scene: bool = False,
) -> list[str]:
    """Validate that modeled games actually use Blender .blend models, drawn runtime PNGs, and studies."""
    errors: list[str] = []
    rec = art_record or {}
    assets = rec.get("assets") or {}
    geometry = rec.get("geometry") or {}
    studies = rec.get("studies") or []

    missing = sorted(set(subjects or []) - assets.keys())
    if missing:
        errors.append("Missing required runtime assets: " + ", ".join(missing))
    invisible = [key for key, asset in assets.items() if asset.get("drawn") and asset.get("visible_frames") == []]
    if invisible:
        errors.append("No visible frame changed when hiding these assets: " + ", ".join(invisible))
    if require_scene:
        absent = [key for key, asset in assets.items() if not asset.get("scene_frames")]
        if absent:
            errors.append("No verified pixels inside the main playfield for: " + ", ".join(absent)
                          + ". Render the registered artwork in play. Sidebar and study images do not count.")
    not_drawn = [key for key, asset in assets.items() if not asset.get("drawn")]
    if not_drawn:
        errors.append(
            "Registered assets were NOT drawn on screen during gameplay capture: "
            + ", ".join(not_drawn)
            + ". Load and display each registered image in the real scene using its entry-relative URL."
        )
    if require_modeled:
        if not assets:
            errors.append(
                "game-art.json must register rendered runtime sprite/image assets in `assets` "
                "(e.g. `{\"assets\": {\"subject\": \"web/assets/subject-sheet.png\", ...}}`)."
            )
        if not geometry:
            errors.append(
                "game-art.json must include verified Blender `.blend` models in `geometry` "
                "(e.g. `{\"geometry\": {\"subject\": \"assets/models/subject.blend\", ...}}`) â€” "
                "do NOT fall back to 2D-only Canvas polygons when Blender 3D modeling is required."
            )
        else:
            missing_geometry = sorted(set(subjects or []) - geometry.keys())
            if missing_geometry:
                errors.append("Missing verified .blend geometry for: " + ", ".join(missing_geometry))
            orphan_geo = sorted(set(geometry.keys()) - set(assets.keys()))
            if orphan_geo:
                errors.append(
                    "Every subject in `geometry` must also have a drawn runtime binding in `assets`: "
                    + ", ".join(orphan_geo)
                )
        if not studies:
            errors.append(
                "game-art.json must include at least one valid PNG study in `studies` "
                "(e.g. orthographic/3/4 clay or render study sheets) so silhouette accuracy can be inspected."
            )

    if lock_geometry and prior_geometry:
        changed = [k for k, v in prior_geometry.items() if geometry.get(k) != v]
        if changed:
            errors.append(
                "The finishing pass modified approved `.blend` geometry hashes for: "
                + ", ".join(changed)
                + ". Preserve the approved `.blend` meshes during `revision` and refine materials, lighting, VFX, backdrop, and HUD."
            )
    return errors


def measure_pacing(workspace: Path, runner: Any, replay: dict[str, Any], timeout: int = 120) -> dict[str, Any] | None:
    _install_capture_script(workspace)
    (workspace / ".agentic" / "in" / "replay.json").write_text(
        json.dumps({**replay, "measure": True}), encoding="utf-8",
    )
    pacing_path = workspace / ".agentic" / "out" / "pacing.json"
    pacing_path.unlink(missing_ok=True)
    res = runner.run("node .agentic/in/game_capture.cjs", workspace, timeout)
    if not res.passed or not pacing_path.is_file():
        return None
    try:
        rec = json.loads(pacing_path.read_text(encoding="utf-8"))
        if all(isinstance(rec.get(k), (int, float)) and math.isfinite(rec[k]) and rec[k] > 0 for k in ("fps", "frames", "elapsed_ms", "p95_frame_ms")):
            return rec
    except Exception:
        return None
    return None


def build_contact_sheet(run_dir: Path, phase: str, groups: list[tuple[str, list[dict[str, Any]]]]) -> tuple[Path, str]:
    rows = [(name, imgs) for name, imgs in groups if imgs]
    if not rows:
        raise ArtCaptureError("No images available to build contact sheet")
    cols = max(len(imgs) for _, imgs in rows)
    cell_w, cell_h = 720, 450
    sheet = Image.new("RGB", (cols * cell_w, len(rows) * (cell_h + 28)), "#141923")
    draw = ImageDraw.Draw(sheet)
    legend: list[str] = []
    for r, (name, imgs) in enumerate(rows):
        for c, rec in enumerate(imgs):
            path = run_dir / rec["path"]
            x, y = c * cell_w, r * (cell_h + 28)
            with Image.open(path) as frame:
                frame.thumbnail((cell_w, cell_h), Image.Resampling.LANCZOS)
                sheet.paste(frame.convert("RGB"), (x, y + 28))
            caption = f"{r + 1}.{c + 1} {name} - {rec['label']}"
            draw.text((x + 8, y + 6), caption.encode("ascii", "replace").decode(), fill="white")
            legend.append(caption)
    target = run_dir / "visual-evidence" / f"{phase}.jpg"
    target.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(target, quality=88)
    return target, "\n".join(legend)


def _scene_difference(original: Path, probe: Path, region: dict | None) -> dict | None:
    """Measure the actual contribution of an asset, excluding panels and unrelated DOM images."""
    if not region:
        return None
    with Image.open(original) as before, Image.open(probe) as after:
        diff = ImageChops.difference(before.convert("RGB"), after.convert("RGB"))
    for box in region["exclude"]:
        diff.paste((0, 0, 0), tuple(box))
    x, y, right, bottom = region["box"]
    scene = diff.crop((x, y, right, bottom))
    r, g, b = scene.split()
    mask = ImageChops.lighter(ImageChops.lighter(r, g), b)
    bounds = mask.getbbox()
    if bounds is None:
        return None
    pixels = scene.width * scene.height - mask.histogram()[0]
    return {"pixels": pixels, "bounds": list(bounds), "playfield": [right - x, bottom - y],
            "area_fraction": round(pixels / (scene.width * scene.height), 6)}


def _verify_visible_assets(
    workspace: Path, runner: Any, replay: dict[str, Any],
    assets: dict[str, Any], images: list[dict[str, Any]], timeout: int,
) -> None:
    """A loaded image can be drawn offscreen, fully transparent or covered by another layer."""
    paths = dict.fromkeys(item["file"] for item in assets.values() if item["drawn"])
    request = workspace / ".agentic/in/replay.json"
    out = workspace / ".agentic/out"
    try:
        regions = json.loads((out / "scene-regions.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ArtCaptureError("Missing or invalid browser playfield evidence.") from exc
    changed: dict[str, list[str]] = {}
    contributions = {}
    for path in paths:
        for image in images:
            (out / ("probe-" + Path(image["path"]).name)).unlink(missing_ok=True)
        request.write_text(json.dumps({**replay, "omitImage": path}), encoding="utf-8")
        result = runner.run("node .agentic/in/game_capture.cjs", workspace, timeout)
        if not result.passed:
            raise ArtCaptureError(f"Visibility check failed for {path}: {result.output[-500:]}")
        changed[path] = []
        contributions[path] = {}
        for image in images:
            frame = Path(image["path"]).name
            probe = out / ("probe-" + frame)
            if not probe.is_file():
                raise ArtCaptureError(f"Missing visibility probe for {path}: {frame}")
            if _file_sha256(probe) != image["sha256"]:
                changed[path].append(frame)
                delta = _scene_difference(out / frame, probe, regions.get(frame))
                if delta:
                    contributions[path][frame] = delta
    for asset in assets.values():
        asset["visible_frames"] = changed.get(asset["file"], [])
        asset["scene_frames"] = contributions.get(asset["file"], {})


def capture_gameplay(
    run_dir: Path,
    workspace: Path,
    runner: Any,
    phase: str,
    replay: dict[str, Any],
    *,
    baseline_fps: float | None = None,
    artist_image: str | None = None,
    timeout: int = 120,
) -> dict[str, Any]:
    """Capture 3 sequential shots + 6-frame motion strip + FPS pacing + art/geometry/IoU checkpoint."""
    _install_capture_script(workspace)
    out_dir = workspace / ".agentic" / "out"
    (out_dir / "art-usage.json").unlink(missing_ok=True)
    (out_dir / "scene-regions.json").unlink(missing_ok=True)
    labels = [(f"frame-{i}.png", shot["label"]) for i, shot in enumerate(replay["shots"], 1)]
    motion_labels = [(f"motion-{i}.png", f"+{i * 150} ms") for i in range(1, 7)]
    for name, _ in labels + motion_labels:
        (out_dir / name).unlink(missing_ok=True)

    (workspace / ".agentic" / "in" / "replay.json").write_text(
        json.dumps({**replay, "artOverrides": {}, "sceneRegions": True}), encoding="utf-8",
    )
    res = runner.run("node .agentic/in/game_capture.cjs", workspace, timeout)
    if not res.passed:
        raise ArtCaptureError(f"{phase} capture failed: {res.output[-1200:]}")

    images: list[dict[str, Any]] = []
    for name, label in labels + motion_labels:
        p = out_dir / name
        if not p.is_file() or p.stat().st_size > 4_000_000:
            raise ArtCaptureError(f"Missing or oversized capture {name}")
        images.append(retain_png(run_dir, phase, name, label, p.read_bytes()))

    # Keep 3 main shots + 1 stitched motion strip (matching v1 visual-evidence layout)
    main_images = images[:3] + [_motion_strip(run_dir, phase, images[2:])]

    pacing = measure_pacing(workspace, runner, replay, timeout=timeout)
    if pacing and baseline_fps:
        pacing["baseline_fps"] = baseline_fps
        pacing["severe_slowdown"] = pacing["fps"] < 30 and pacing["fps"] < (baseline_fps / 2.0)
    elif pacing:
        pacing["severe_slowdown"] = False

    art_record = _collect_art_checkpoint(
        run_dir, workspace, runner, phase, artist_image=artist_image, timeout=timeout,
    )
    if phase != "first-playable" and art_record["assets"]:
        _verify_visible_assets(workspace, runner, replay, art_record["assets"], images, timeout)
    checkpoint = run_dir / "visual-evidence" / phase / "art.json"
    checkpoint.write_text(json.dumps(art_record, indent=2), encoding="utf-8")
    return {
        "phase": phase,
        "images": main_images,
        "pacing": pacing,
        "art": art_record,
    }


def stage_references_into_workspace(run_dir: Path, workspace: Path, ref_records: list[dict[str, Any]]) -> None:
    in_dir = workspace / ".agentic" / "in"
    in_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(V1_TOOLS_DIR / "game_surface.py", in_dir / "game_surface.py")
    if not ref_records:
        return
    index = []
    for idx, rec in enumerate(ref_records[:6], 1):
        src = run_dir / rec["path"]
        if not src.is_file():
            continue
        name = f"art-reference-{idx}.png"
        shutil.copyfile(src, in_dir / name)
        index.append({"file": name, "label": rec.get("label", name), "source": rec.get("source")})
    (in_dir / "art-references.json").write_text(json.dumps(index, indent=2), encoding="utf-8")


_REF_USER_AGENT = "local-inference-workbench/1.0 (+https://localhost)"
_SKIP_IMAGE_TOKENS = (
    "logo", "icon", "favicon", "avatar", "sprite", "badge", "button",
    "banner", "spacer", "pixel", "placeholder", "doubleclick", "analytics",
    "masthead", "header", "footer", "sidebar", "navigation",
    "site-logo", "wiki-wordmark", "fandom-logo", "social", "spinner",
)


def _download_image_as_png(url: str, timeout: int = 12, referer: str | None = None) -> bytes | None:
    try:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return None
        headers = {
            "User-Agent": _REF_USER_AGENT,
            "Accept": "image/png,image/jpeg,image/webp;q=0.9,*/*;q=0.5",
        }
        if referer:
            headers["Referer"] = referer
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            raw = resp.read(4_500_000)
        if not raw or len(raw) > 4_000_000:
            return None
        if "svg" in ctype or url.lower().split("?")[0].endswith(".svg"):
            return None
        if "image" not in ctype and not re.search(r"\.(png|jpe?g|webp)(?:$|[/?])", url.lower()):
            return None
        with Image.open(io.BytesIO(raw)) as img:
            rgb = img.convert("RGB")
            w, h = rgb.size
            if max(w, h) < 200 or min(w, h) < 96 or max(w, h) > 4 * min(w, h):
                return None
            # Reject flat blank/single-color placeholder images
            extrema = rgb.getextrema()
            if all(lo == hi for lo, hi in extrema):
                return None
            rgb.thumbnail((1024, 768), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            rgb.save(buf, format="PNG")
            return buf.getvalue()
    except Exception:
        return None


def _mediawiki_pageimage(page_url: str, timeout: int = 10) -> list[str]:
    """Fetch primary infobox image from MediaWiki / Fandom wikis via public api.php."""
    parsed = urllib.parse.urlsplit(page_url)
    if "/wiki/" not in parsed.path:
        return []
    title = urllib.parse.unquote(parsed.path.split("/wiki/", 1)[1]).strip("/")
    if not title or ":" in title:
        return []
    origin = f"{parsed.scheme}://{parsed.netloc}"
    api_paths = ["/api.php", "/w/api.php"]
    urls: list[str] = []
    for api_path in api_paths:
        params = urllib.parse.urlencode({
            "action": "query",
            "titles": title,
            "prop": "pageimages|images",
            "pithumbsize": "960",
            "piprop": "thumbnail|original",
            "format": "json",
        })
        try:
            req = urllib.request.Request(
                f"{origin}{api_path}?{params}",
                headers={"User-Agent": _REF_USER_AGENT, "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read(200_000).decode("utf-8", errors="replace"))
            pages = (data.get("query") or {}).get("pages") or {}
            for page in pages.values():
                if not isinstance(page, dict):
                    continue
                for key in ("thumbnail", "original"):
                    src = (page.get(key) or {}).get("source")
                    if isinstance(src, str) and src.startswith(("http://", "https://")):
                        urls.append(src)
            if urls:
                return urls
        except Exception:
            continue
    return urls


class _ArticleImages(HTMLParser):
    """Rank article illustrations, including full-size links on older gallery pages."""

    def __init__(self, query: str):
        super().__init__()
        self.terms = {s for s in re.findall(r"[a-z0-9]+", query.lower()) if len(s) >= 3}
        self.link = ""
        self.candidates: list[tuple[int, str]] = []

    def handle_starttag(self, tag, attrs):
        fields = {k: v or "" for k, v in attrs}
        if tag == "a":
            self.link = fields.get("href", "")
        elif tag == "meta" and (fields.get("property") or fields.get("name")) in ("og:image", "twitter:image"):
            self.candidates.append((1, fields.get("content", "")))
        elif tag == "img":
            src = fields.get("data-src") or fields.get("src", "")
            description = " ".join(fields.get(k, "") for k in ("alt", "title", "id", "class"))
            if any(token in (src + " " + description).lower() for token in _SKIP_IMAGE_TOKENS):
                return
            linked = self.link if re.search(r"\.(png|jpe?g|webp)(?:$|[?#])", self.link, re.I) else ""
            matches = self.terms.intersection(re.findall(r"[a-z0-9]+", (description + " " + src + " " + linked).lower()))
            score = 2 * len(matches)
            if linked:
                self.candidates.append((score + 3, linked))
            self.candidates.append((score, src))

    def handle_endtag(self, tag):
        if tag == "a":
            self.link = ""


def _extract_page_images(page_url: str, timeout: int = 10, query: str = "") -> list[str]:
    """Safely extract candidate reference image URLs from a public web page (og:image + content <img>)."""
    candidates: list[str] = []
    # Try MediaWiki pageimages API first for clean infobox images (e.g. Memory Alpha, Wikipedia, Fandom)
    candidates.extend(_mediawiki_pageimage(page_url, timeout=min(timeout, 8)))
    try:
        req = urllib.request.Request(
            page_url,
            headers={
                "User-Agent": _REF_USER_AGENT,
                "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "html" not in ctype:
                return candidates
            raw_html = resp.read(350_000).decode("utf-8", errors="replace")
    except Exception:
        return candidates

    parser = _ArticleImages(query)
    parser.feed(raw_html)
    raw_urls = [url for _, url in sorted(parser.candidates, key=lambda item: -item[0])]

    seen = set(candidates)
    for u in raw_urls:
        u = _html.unescape(u).strip()
        if not u or u.startswith("data:"):
            continue
        full = urllib.parse.urljoin(page_url, u)
        low = full.lower()
        if not full.startswith(("http://", "https://")) or full in seen:
            continue
        if any(tok in low for tok in _SKIP_IMAGE_TOKENS) or low.split("?")[0].endswith(".svg"):
            continue
        # Strip Fandom /scale-to-width-down/ small thumbnails to get full resolution
        full = re.sub(r"/revision/latest/scale-to-width-down/\d+", "/revision/latest", full)
        seen.add(full)
        candidates.append(full)
        if len(candidates) >= 8:
            break
    return candidates


def _search_exa_reference_images(query: str, limit: int = 4, timeout: int = 12) -> list[tuple[str, str, str]]:
    """Use keyless Exa search to find public reference pages and extract clean subject images."""
    try:
        from orchestrator.exa_search import ExaResearch
    except Exception:
        return []
    try:
        cfg = SimpleNamespace(enabled=True, timeout_seconds=timeout, results_per_query=limit)
        researcher = ExaResearch(cfg)
        receipt = researcher._fetch(query)
        if receipt.get("error") or not receipt.get("body"):
            return []
        rows = ExaResearch.results(json.loads(receipt["body"]))
    except Exception:
        return []

    found: list[tuple[str, str, str]] = []
    seen_img: set[str] = set()
    for row in rows[:limit]:
        page_url = str(row.get("url") or "").strip()
        title = str(row.get("title") or "").strip()[:160]
        if not page_url.startswith(("http://", "https://")):
            continue
        for img_url in _extract_page_images(page_url, timeout=min(timeout, 10), query=query):
            if img_url not in seen_img:
                seen_img.add(img_url)
                found.append((title, img_url, page_url))
    return found


def _search_wikimedia_images(query: str, limit: int = 3, timeout: int = 10) -> list[tuple[str, str]]:
    """Query Wikimedia Commons public API for openly licensed visual references (fallback)."""
    params = urllib.parse.urlencode({
        "action": "query",
        "generator": "search",
        "gsrnamespace": "6",
        "gsrsearch": query,
        "gsrlimit": str(limit),
        "prop": "imageinfo",
        "iiprop": "url|mime",
        "iiurlwidth": "960",
        "format": "json",
    })
    url = f"https://commons.wikimedia.org/w/api.php?{params}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "local-inference-workbench/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        pages = (data.get("query") or {}).get("pages") or {}
        found: list[tuple[str, str]] = []
        for page in pages.values():
            infos = page.get("imageinfo") or []
            if not infos:
                continue
            info = infos[0]
            mime = str(info.get("mime") or "")
            if not mime.startswith("image/") or "svg" in mime:
                continue
            img_url = info.get("thumburl") or info.get("url")
            title = str(page.get("title") or "").replace("File:", "")[:160]
            if img_url:
                found.append((title, img_url))
        return found
    except Exception:
        return []


def research_visual_references(
    run_dir: Path,
    queries: list[str],
    *,
    max_images: int = 3,
    timeout: int = 12,
    subject: str = "",
    excluded: set[str] | None = None,
    audit: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Host-owned public visual reference fetcher (Exa public pages + Wikimedia fallback; sandbox stays offline)."""
    records: list[dict[str, Any]] = []
    from .references import identity_match

    def candidates(query):
        yield from _search_exa_reference_images(query, limit=3, timeout=timeout)
        for title, url in _search_wikimedia_images(query, limit=3, timeout=timeout):
            yield title, url, ""

    seen = set(excluded or ())
    for q in queries[:4]:
        if len(records) >= max_images:
            break
        downloads = 0
        for title, img_url, page_url in candidates(q):
            if img_url in seen:
                continue
            seen.add(img_url)
            if subject and not identity_match(subject, title, page_url, img_url):
                if audit is not None:
                    audit.append(dict(subject=subject, query=q, source=img_url, page_url=page_url,
                                      title=title, verdict="unconfirmed identity"))
                continue
            downloads += 1
            if downloads > 6:
                break
            data = _download_image_as_png(img_url, timeout=timeout, referer=page_url or None)
            if not data:
                continue
            digest = hashlib.sha256(data).hexdigest()
            if digest in seen:
                continue
            seen.add(digest)
            rec = retain_png(run_dir, "research", f"reference-{digest}.png", title or img_url[:120], data)
            rec.update(source=img_url, page_url=page_url, title=title, query=q, subject=subject)
            records.append(rec)
            break
    return records


def collect_visual_frames(
    run_dir: Path,
    state: Any,
    phase: str,
    *,
    prior_phase: str | None = None,
    include_contact_sheet: bool = True,
    max_frames: int = 6,
) -> tuple[list[tuple[str, bytes]], str]:
    """Build contact sheet and package bounded PNG frames for multimodal critique or artist turns."""
    groups: list[tuple[str, list[dict[str, Any]]]] = []
    if state.reference_images:
        groups.append(("Reference", state.reference_images[:3]))
    if state.art_research:
        groups.append(("Researched ref", state.art_research[:6]))
    if state.planning_mockup_image:
        groups.append(("Plan", [state.planning_mockup_image]))
    if prior_phase and prior_phase in state.visual_evidence:
        groups.append((f"Prior ({prior_phase})", state.visual_evidence[prior_phase].get("images", [])[:4]))
    cur = state.visual_evidence.get(phase, {})
    if cur.get("images"):
        groups.append((phase, cur["images"][:4]))
    studies = (cur.get("art") or {}).get("studies") or []
    if studies:
        groups.append((f"{phase} studies", studies[:4]))

    sheet_path, legend = build_contact_sheet(run_dir, phase, groups)
    frames: list[tuple[str, bytes]] = []
    if include_contact_sheet and sheet_path.is_file():
        with Image.open(sheet_path) as img:
            img.thumbnail((1280, 800), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="PNG")
            frames.append((f"Contact sheet ({phase})", buf.getvalue()))
    # Also attach the crispest individual frames (opening + busy action + studies) so fine details are readable.
    extras: list[tuple[str, dict[str, Any]]] = []
    for item in (cur.get("images") or [])[:2]:
        extras.append((f"{phase} â€” {item['label']}", item))
    # Keep the source views sharp across revisions. Studies remain in the contact sheet.
    for i, item in enumerate([*state.reference_images, *state.art_research], 1):
        extras.append((f"I{i} {item.get('subject') or item['label']}", item))
    for item in studies[:2]:
        extras.append((f"Study - {item['label']}", item))

    for label, rec in extras:
        if len(frames) >= max_frames:
            break
        p = run_dir / rec["path"]
        if p.is_file():
            frames.append((label, p.read_bytes()))
    return frames, legend


def fit_feedback_text(art_record: dict[str, Any] | None) -> str:
    if not art_record:
        return ""
    return game_fit.feedback(art_record.get("fit") or {})


def write_art_lock(workspace: Path, art_record: dict[str, Any] | None) -> bool:
    if not art_record:
        return False
    pins = {"assets": art_record.get("assets") or {}, "geometry": art_record.get("geometry") or {}}
    if not pins["assets"] and not pins["geometry"]:
        return False
    (workspace / ART_LOCK_FILE).write_text(json.dumps(pins, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return True
