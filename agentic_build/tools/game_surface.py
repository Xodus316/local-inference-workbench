"""Generic surface sampling for procedural models. Coordinates and units belong to the caller."""
from bisect import bisect_right
from math import isfinite


def profile(stations):
    """Return a smooth interpolator for rows of (position, value, ...), clamped at both ends."""
    rows = [tuple(row) for row in stations]
    xs = [row[0] for row in rows if row]
    if (len(rows) < 2 or len(rows[0]) < 2 or len(xs) != len(rows)
            or any(len(row) != len(rows[0]) or not all(map(isfinite, row)) for row in rows)
            or any(a >= b for a, b in zip(xs, xs[1:]))):
        raise ValueError("Use equal length finite rows with strictly increasing positions")

    def sample(x):
        i = max(0, min(len(xs)-2, bisect_right(xs, x)-1))
        left, right = rows[i:i+2]
        before, after = rows[max(0, i-1)], rows[min(len(rows)-1, i+2)]
        length = right[0] - left[0]
        t = min(1, max(0, (x-left[0])/length))
        values = []
        for k in range(1, len(left)):
            delta = right[k]-left[k]
            # Bound endpoint slopes to prevent overshoot across thin sections.
            def slope(a, b):
                raw = length*(b[k]-a[k])/(b[0]-a[0])
                return delta*max(0, min(2, raw/delta)) if delta else 0
            m0, m1 = slope(before, right), slope(left, after)
            values.append(left[k] + t*t*(3-2*t)*delta + t*(1-t)*((1-t)*m0-t*m1))
        return tuple(values)
    return sample


def patch(surface, bounds, *, rows=32, columns=6, lift=0, reverse=False):
    """Sample (u, v) -> xyz within (u, v_min, v_max) stations. Offset along local normals."""
    if rows < 1 or columns < 1 or not isfinite(lift):
        raise ValueError("Invalid patch subdivision or lift")
    bounds = list(bounds)
    span = profile(bounds)
    if any(a >= b for _, a, b in bounds):
        raise ValueError("Surface bands require positive width")
    vertices, faces = [], []
    for i in range(rows+1):
        u = bounds[0][0] + (bounds[-1][0]-bounds[0][0])*i/rows
        low, high = span(u)
        if low >= high:
            raise ValueError("Intersecting patch boundaries")
        for j in range(columns+1):
            point = tuple(surface(u, low+(high-low)*j/columns))
            if len(point) != 3 or not all(map(isfinite, point)):
                raise ValueError("Expected a finite 3D point")
            index = len(vertices)
            vertices.append(point)
            if i and j:
                face = (index-columns-2, index-1, index, index-columns-1)
                faces.append(face[::-1] if reverse else face)
    if lift:
        from mathutils import Vector
        points = list(map(Vector, vertices))
        stride = columns+1
        for index, point in enumerate(points):
            i, j = divmod(index, stride)
            du = points[index+stride if i < rows else index]-points[index-stride if i else index]
            dv = points[index+1 if j < columns else index]-points[index-1 if j else index]
            normal = du.cross(dv)
            if not normal.length:
                raise ValueError("Degenerate surface normal")
            vertices[index] = tuple(point + normal.normalized()*(-lift if reverse else lift))
    return vertices, faces


def mesh(name, vertices, faces, *, material=None, thickness=0):
    """Create a smooth editable Blender mesh, optionally with non-destructive thickness."""
    import bpy
    data = bpy.data.meshes.new(name)
    data.from_pydata(vertices, [], faces)
    data.update()
    obj = bpy.data.objects.new(name, data)
    bpy.context.collection.objects.link(obj)
    for face in data.polygons:
        face.use_smooth = True
    if material is not None:
        data.materials.append(material)
    if thickness:
        obj.modifiers.new("Thickness", "SOLIDIFY").thickness = thickness
    return obj
