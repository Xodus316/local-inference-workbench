"""Bind gameplay comparisons to the art actually served by the replay."""
import hashlib
import json
import re
import shutil
from pathlib import Path, PurePosixPath

from PIL import Image, ImageDraw

from .game_evidence import check_png
from . import game_fit
from .runner import DockerRunner


class AssetMismatch(ValueError):
    pass


LOCK = "game-art.lock.json"
VISUAL = {".png", ".jpg", ".jpeg", ".svg", ".webp", ".avif", ".gif", ".glb", ".gltf", ".ktx2", ".obj"}


def local(root, name):
    if not isinstance(name, str) or not name or any(c in name for c in "\\:") or any(
            part.startswith(".") or not part for part in name.split("/")):
        raise AssetMismatch(f"Expected a project-relative art path, got {name!r}")
    path = root / name
    if not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
        raise AssetMismatch(f"Missing project art file {name}")
    return path


def read_json(path):
    if path.stat().st_size > 2_000_000:
        raise AssetMismatch("Oversized art manifest or replay receipt")
    try:
        obj = json.loads(path.read_bytes())
    except ValueError as error:
        raise AssetMismatch(f"Invalid JSON in {path.name}") from error
    if not isinstance(obj, dict):
        raise AssetMismatch(f"Expected an object in {path.name}")
    return obj


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def geometry_hashes(run, shapes):
    hashes = {}
    models = {}
    for key,name in shapes.items():
        path = local(run.workspace.path,name)
        if path.suffix.lower() == ".blend":
            models[key] = name
        else:
            hashes[key] = digest(path)
    if models:
        run.write_input("geometry-input.json",models)
        shutil.copyfile(Path(__file__).parent/"tools/game_geometry.py",run.workspace.agentic/"in/game_geometry.py")
        output = run.workspace.agentic/"out/geometry-result.json"
        output.unlink(missing_ok=True)
        command = "blender --background --disable-autoexec --python-exit-code 1 --python .agentic/in/game_geometry.py"
        if run.config.sandbox.kind == "docker":
            sandbox = run.config.sandbox.model_copy(update={"image":run.agent.artist_image()})
            check = DockerRunner(sandbox).run(command,run.workspace.path,run.config.limits.command_timeout_seconds)
        else:
            check = run.run_command(command)
        if not check.passed:
            raise AssetMismatch("Blender could not verify the model geometry: "+check.output[-600:])
        if output.resolve() != run.workspace.path/".agentic/out/geometry-result.json":
            raise AssetMismatch("Invalid Blender geometry receipt")
        verified = read_json(output)
        if verified.keys() != models.keys() or not all(isinstance(v,str) and re.fullmatch("[0-9a-f]{64}",v)
                                                       for v in verified.values()):
            raise AssetMismatch("Incomplete Blender geometry receipt")
        hashes.update(verified)
    return hashes


def pass_key(phase):
    if phase == "first-pass":
        return "game_visuals"
    if phase.startswith("shape-refined"):
        return "game_shape"
    if phase.startswith("revised"):
        return "game_revision"
    return None


def prior_phase(state, key):
    if key == "game_revision" and state.get("finish_phase"):
        return state["finish_phase"]
    if key in ("game_revision", "game_shape"):
        return state.get("shape_phase", "first-pass")
    return "baseline"


def checkpoint(run, phase, *, overrides=None):
    root = run.workspace.path
    manifest = root / "game-art.json"
    spec = read_json(local(root, manifest.name)) if manifest.exists() else {}
    usage = run.workspace.agentic / "out/art-usage.json"
    key = pass_key(phase)
    art_step = run.state.get(key, {})
    required = (run.state.get("modeled_game_assets") and key
                and art_step.get("status") == "passed host checks")
    if required and not spec.get("assets"):
        raise AssetMismatch("Register the modeled gameplay subjects in game-art.json")
    if not usage.exists() and not spec and not (root/LOCK).exists() and run.config.commands.capture_game:
        return None
    if usage.resolve() != root / ".agentic/out/art-usage.json" or not usage.is_file():
        raise AssetMismatch("Capture must write the observed runtime files to .agentic/out/art-usage.json")
    seen = read_json(usage)
    assets = spec.get("assets", {})
    if not isinstance(assets, dict) or not all(isinstance(v, str) for v in assets.values()):
        raise AssetMismatch("game-art.json assets must map stable subject IDs to runtime file paths")
    bindings = {name:name for name,row in seen.items() if PurePosixPath(name).suffix.lower() in VISUAL
                and name not in assets.values() and (not assets or isinstance(row,dict) and row.get("drawn"))}
    bindings.update(assets)
    output = run.dir / "visual-evidence" / phase
    blobs = run.dir / "visual-evidence/art-blobs"
    blobs.mkdir(parents=True, exist_ok=True)
    result = {}
    for key, name in bindings.items():
        path = local(root, name)
        row = seen.get(name)
        if not isinstance(row, dict) or not isinstance(row.get("sha256"), str):
            raise AssetMismatch(f"Replay did not load approved asset {key} from {name}")
        sha = row["sha256"]
        if overrides and name in overrides:
            if sha != overrides[name]:
                raise AssetMismatch(f"Replay did not use comparison version of {key}")
        else:
            if sha != digest(path):
                raise AssetMismatch(f"Replay bytes differ from the selected {key} at {name}")
            if not (blobs / sha).exists() or digest(blobs / sha) != sha:
                shutil.copyfile(path, blobs / sha)
        result[key] = {"file": name, "sha256": sha, "drawn": row.get("drawn") is True}
    studies = []
    shapes = spec.get("geometry", {})
    if not isinstance(shapes, dict):
        raise AssetMismatch("geometry must map subject IDs to geometry-only source paths")
    if shapes.keys() - assets.keys():
        raise AssetMismatch("Each modeled subject must also have a runtime binding in assets")
    geometry = geometry_hashes(run,shapes)
    entries = spec.get("studies", [])
    if not isinstance(entries,list):
        raise AssetMismatch("studies must be a list of labeled PNGs")
    for item in entries:
        if not isinstance(item, dict) or not isinstance(item.get("label"), str):
            raise AssetMismatch("Each study needs a label and a PNG path")
        path = local(root,item.get("path"))
        if path.stat().st_size > 4_000_000:
            raise AssetMismatch(f"Oversized study {path.name}")
        data = path.read_bytes()
        try:
            check_png(data)
        except ValueError as error:
            raise AssetMismatch(f"Invalid study {path.name}") from error
        target = output / f"study-{len(studies)+1}.png"
        target.write_bytes(data)
        studies.append({"path":target.relative_to(run.dir).as_posix(), "label":item["label"],
                        "sha256":hashlib.sha256(data).hexdigest(), "source":item.get("source")})
    if required and (not geometry or not studies):
        raise AssetMismatch("Modeled subjects need a geometry-only checkpoint and a reference/clay study")
    record = {"assets":result, "geometry":geometry, "studies":studies}
    if phase == "first-pass" or phase.startswith("shape-refined"):
        record["fit"] = game_fit.measurements(run, entries, phase)
    if phase == "baseline" and (root/LOCK).is_file():
        previous = read_json(local(root,LOCK))
        verify(previous,record,locked=True)
        targets = set(run.state.get("art_targets",[]))
        if "*" not in targets:
            record["protected"] = {section:{key:value for key,value in previous.get(section,{}).items()
                                            if key not in targets} for section in ("assets","geometry")}
    (output / "art.json").write_text(json.dumps(record, indent=2), encoding="utf8")
    return record


def saved(run, phase):
    path = run.dir / "visual-evidence" / phase / "art.json"
    return read_json(path) if path.is_file() else {}


def pins(record):
    return {k:record.get(k,{}) for k in ("assets","geometry")}


def verify(prior, current, *, locked=False, history=()):
    for key, before in prior.get("assets", {}).items():
        assets = current.get("assets", {})
        after = assets.get(key) or (next((v for v in assets.values() if v["file"] == key),None)
                                    if key == before["file"] else None)
        if not after or (before["drawn"] and not after["drawn"]):
            raise AssetMismatch(f"Replay lost previously used art for {key}")
        if after["sha256"] != before["sha256"] and (locked or any(
                row.get("assets", {}).get(key, {}).get("sha256") == after["sha256"] for row in history)):
            raise AssetMismatch(f"Replay switched away from the approved version of {key}")
    if any(current.get("geometry", {}).get(k) != v for k,v in prior.get("geometry", {}).items()):
        raise AssetMismatch("The finishing pass changed the approved geometry")


def compare(run, replay, phase, final_images):
    """Switch just one subject's bytes in the selected scene, then replay the same inputs."""
    from . import game_review
    selected = saved(run, phase)
    previous = [saved(run,p) for p in ("baseline",run.state.get("shape_phase","first-pass")) if p != phase]
    clips = []
    if not replay or run.config.commands.capture_game:
        return clips
    for key, asset in selected.get("assets", {}).items():
        candidates = (row.get("assets", {}).get(key) or row.get("assets", {}).get(asset["file"])
                      for row in previous)
        old = next((item for item in candidates if item and item["sha256"] != asset["sha256"]), None)
        if not old:
            continue
        sha = old["sha256"]
        source = run.dir / "visual-evidence/art-blobs" / sha
        if not re.fullmatch("[a-f0-9]{64}",sha) or digest(source) != sha:
            raise AssetMismatch(f"Invalid saved comparison art for {key}")
        folder = run.workspace.agentic / "in/art-override"
        folder.mkdir(exist_ok=True)
        shutil.copyfile(source, folder / sha)
        label = "comparison-" + hashlib.sha256(key.encode()).hexdigest()[:16]
        override = {asset["file"]:sha}
        try:
            before = game_review.capture(run,label,replay=replay,overrides=override)
            control = saved(run,label)
            companions = {k:v for k,v in selected["assets"].items() if v["file"] != asset["file"]}
            if control["assets"].keys() != selected["assets"].keys():
                raise AssetMismatch("The comparison changed the scene's asset inventory")
            verify({"assets":companions}, control, locked=True)
            if control["assets"][key]["sha256"] != sha or (old["drawn"] and not control["assets"][key]["drawn"]):
                raise AssetMismatch(f"Comparison failed to display previous {key}")
        except (game_review.ReplayInputError, AssetMismatch) as error:
            clips.append({"asset":key,"unavailable":str(error)})
            continue
        frames = []
        for a,b in zip(before[-1]["frames"],final_images[-1]["frames"],strict=True):
            canvas = Image.new("RGB",(1280,424),"#141923")
            draw = ImageDraw.Draw(canvas)
            for i,(record,title) in enumerate([(a,"Previous"),(b,"Selected")]):
                with Image.open(run.dir/record["path"]) as image:
                    image.thumbnail((640,400))
                    canvas.paste(image,(640*i,24))
                draw.text((640*i+8,4),title,fill="white")
            frames.append(canvas)
        target = run.dir/"visual-evidence"/label/"comparison.webp"
        frames[0].save(target,save_all=True,append_images=frames[1:],duration=150,loop=0,lossless=True)
        clips.append({"asset":key,"previous":sha,"selected":asset["sha256"],
                      "path":target.relative_to(run.dir).as_posix()})
    return clips
