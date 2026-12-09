"""Run in background Blender. Fingerprint evaluated meshes while ignoring material edits."""
import hashlib
import json
from pathlib import Path
import struct

import bpy

root = Path.cwd()
models = json.loads((root / ".agentic/in/geometry-input.json").read_text())
result = {}
for key, name in models.items():
    bpy.ops.wm.open_mainfile(filepath=str(root / name), load_ui=False, use_scripts=False)
    graph = bpy.context.evaluated_depsgraph_get()
    parts = []
    for instance in graph.object_instances:
        obj = instance.object
        if obj.type != "MESH":
            continue
        mesh = obj.to_mesh()
        try:
            part = hashlib.sha256()
            part.update(struct.pack("<II", len(mesh.vertices), len(mesh.polygons)))
            for vert in mesh.vertices:
                part.update(struct.pack("<3f", *(instance.matrix_world @ vert.co)))
            for face in mesh.polygons:
                part.update(struct.pack("<I", len(face.vertices)))
                part.update(struct.pack(f"<{len(face.vertices)}I", *face.vertices))
            parts.append(part.digest())
        finally:
            obj.to_mesh_clear()
    if not parts:
        raise ValueError(f"No meshes in {name}")
    result[key] = hashlib.sha256(b"".join(sorted(parts))).hexdigest()
(root / ".agentic/out/geometry-result.json").write_text(json.dumps(result))
