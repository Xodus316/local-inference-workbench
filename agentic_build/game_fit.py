"""Compare silhouettes at equal scale while preserving aspect ratio and empty space."""
from io import BytesIO
import hashlib
import json

from PIL import Image, ImageChops

from .game_evidence import check_png


def mask(data):
    check_png(data)
    with Image.open(BytesIO(data)) as source:
        alpha = source.convert("RGBA").getchannel("A")
        plane = alpha if alpha.getextrema()[0] < 128 else source.convert("L")
        binary = plane.point(lambda value: 255 if value >= 128 else 0)
    box = binary.getbbox()
    if not box or min(binary.size) < 8:
        raise ValueError("Use nonempty silhouettes at least 8 pixels across")
    cropped = binary.crop(box)
    scale = 256/max(cropped.size)
    size = tuple(max(1, round(n*scale)) for n in cropped.size)
    result = Image.new("L", (256, 256))
    result.paste(cropped.resize(size, Image.Resampling.NEAREST), ((256-size[0])//2, (256-size[1])//2))
    return result


def dimensions(image):
    cropped = image.crop(image.getbbox())
    w, h = cropped.size
    sections = []
    for pct in (10, 25, 50, 75, 90):
        x = w*pct//100
        strip = cropped.crop((x, 0, x+1, h))
        box = strip.getbbox()
        if box:
            sections.append([box[1], box[3], box[3]-box[1]-strip.histogram()[255]])
        else:
            sections.append(None)
    return {"width": w, "height": h, "sections": sections}


def compare(reference, candidate):
    target, actual = mask(reference), mask(candidate)
    intersection = ImageChops.darker(target, actual).histogram()[255]
    union = ImageChops.lighter(target, actual).histogram()[255]
    return {"iou": round(intersection/union, 5), "target": dimensions(target),
            "actual": dimensions(actual), "reference_sha256": hashlib.sha256(reference).hexdigest()}


def measurements(run, studies, phase):
    from .game_art import AssetMismatch, local, saved
    scores = {}
    for item in studies:
        if "reference_mask" not in item and "render_mask" not in item:
            continue
        label = item["label"]
        if not label or label in scores:
            raise AssetMismatch("Measured views require unique, stable labels")
        try:
            paths = [local(run.workspace.path, item.get(k)) for k in ("reference_mask", "render_mask")]
            if any(p.stat().st_size > 4_000_000 for p in paths):
                raise ValueError("Mask exceeds 4 MB")
            scores[label] = compare(*(p.read_bytes() for p in paths))
        except ValueError as error:
            raise AssetMismatch(f"Invalid silhouette pair for {label}: {error}") from error
    if phase.startswith("shape-refined"):
        previous = saved(run, run.state.get("shape_phase", "first-pass")).get("fit", {})
        for label, record in previous.items():
            if scores.get(label, {}).get("reference_sha256") != record["reference_sha256"]:
                raise AssetMismatch(f"Missing or changed reference mask for {label}")
    return scores


def weakest(scores):
    return min((v["iou"] for v in scores.values()), default=None)


def feedback(scores):
    if not scores:
        return ""
    return ("\nMatched silhouettes, longest dimension normalized to 256 pixels. Sections at 10, 25, "
            "50, 75 and 90 percent of width give [top, bottom, internal gap pixels] from the top of "
            "each bounding box. Compare target to actual and correct the weakest views first.\n" +
            json.dumps({k: {field: v[field] for field in ("iou", "target", "actual")}
                        for k, v in scores.items()}))
