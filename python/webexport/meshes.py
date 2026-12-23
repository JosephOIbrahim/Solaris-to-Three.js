"""Mesh reading shared by the glTF and X3D writers, and by the profiles that report on them.

One answer to "which faces take which material" and "how does a face become triangles", so a
format cannot draw one thing and report another. Pure pxr, no Houdini.
"""
from __future__ import annotations

from collections.abc import Iterator

from pxr import Gf, Usd, UsdGeom, UsdShade, UsdVol

from .inventory import _bound_material as bound_material
from .progress import tick
from .surfaces import attr_value

__all__ = ["attr_value", "mean_depth", "bound_material", "display_color", "drawn", "instance_groups", "is_visible",
           "material_parts", "prototype_paths", "prototype_prims", "prototype_xform", "select_faces",
           "stage_time", "stage_time_code",
           "triangulate_corners", "under"]


# ---- what is drawn ------------------------------------------------------------------------

def stage_time(prim) -> float:
    """The time a static node is written at: the stage start if authored, else 1.0."""
    stage = prim.GetStage()
    if stage.HasAuthoredTimeCodeRange() or stage.GetRootLayer().HasStartTimeCode():
        return float(stage.GetStartTimeCode())
    return 1.0


def stage_time_code(stage: Usd.Stage) -> Usd.TimeCode:
    return Usd.TimeCode(stage_time(stage.GetPseudoRoot()))


def is_visible(prim, tc: Usd.TimeCode) -> bool:
    return UsdGeom.Imageable(prim).ComputeVisibility(tc) != UsdGeom.Tokens.invisible


def _rendered(prim) -> bool:
    return UsdGeom.Imageable(prim).ComputePurpose() in ("default", "render")


def prototype_paths(stage: Usd.Stage) -> set[str]:
    """Every path a PointInstancer names as a prototype. Those prims draw through it, never in place."""
    return {str(target) for prim in Usd.PrimRange.Stage(stage, Usd.TraverseInstanceProxies())
            if prim.IsA(UsdGeom.PointInstancer)
            for target in UsdGeom.PointInstancer(prim).GetPrototypesRel().GetTargets()}


def under(prim, roots: set[str]) -> bool:
    """True when the prim is one of roots, or below one."""
    path = str(prim.GetPath())
    while path:
        if path in roots:
            return True
        path = path.rpartition("/")[0]
    return False


def prototype_prims(proto) -> list:
    """The prims a prototype draws: rendered purpose, and not hidden inside the prototype."""
    out = []
    walk = iter(Usd.PrimRange(proto, Usd.TraverseInstanceProxies()))
    for prim in walk:
        if prim != proto and prim.IsA(UsdGeom.Imageable) and attr_value(
                UsdGeom.Imageable(prim).GetVisibilityAttr(), Usd.TimeCode.Default()) == UsdGeom.Tokens.invisible:
            walk.PruneChildren()
        elif prim.IsA(UsdGeom.PointInstancer):
            out.append(prim)  # nested: the writers cannot draw it, and the reports say so
            walk.PruneChildren()
        elif prim.IsA(UsdGeom.Gprim) and _rendered(prim):
            out.append(prim)
    return out


def instance_groups(instancer: UsdGeom.PointInstancer, tc: Usd.TimeCode) -> dict[int, list[int]]:
    """prototype index -> the visible instances that use it."""
    positions = attr_value(instancer.GetPositionsAttr(), tc) or ()
    proto_indices = attr_value(instancer.GetProtoIndicesAttr(), tc)
    hidden = set(attr_value(instancer.GetInvisibleIdsAttr(), tc) or ())
    ids = attr_value(instancer.GetIdsAttr(), tc)
    n_protos = len(instancer.GetPrototypesRel().GetTargets())
    groups: dict[int, list[int]] = {}
    for i in range(len(positions)):
        if (int(ids[i]) if ids is not None and i < len(ids) else i) in hidden:
            continue
        p = int(proto_indices[i]) if proto_indices is not None and i < len(proto_indices) else 0
        if 0 <= p < n_protos:
            groups.setdefault(p, []).append(i)
    return groups


def drawn(stage: Usd.Stage, tc: Usd.TimeCode) -> Iterator:
    """Every prim a renderer would draw as geometry at tc, once each, prototypes included.

    The reports and the writers' own check both start here, so this list is what "nothing was
    lost" is measured against. Volumes are left out: they have their own report line.
    """
    protos = prototype_paths(stage)
    seen: set[str] = set()
    for prim in Usd.PrimRange.Stage(stage, Usd.TraverseInstanceProxies()):
        tick()
        found = []
        if prim.IsA(UsdGeom.PointInstancer):
            if not under(prim, protos) and is_visible(prim, tc):
                instancer = UsdGeom.PointInstancer(prim)
                targets = instancer.GetPrototypesRel().GetTargets()
                for index in sorted(instance_groups(instancer, tc)):
                    proto = stage.GetPrimAtPath(targets[index])
                    if proto:
                        found += prototype_prims(proto)
        elif (prim.IsA(UsdGeom.Gprim) and _rendered(prim) and not under(prim, protos)
              and is_visible(prim, tc)):
            found = [prim]
        for item in found:
            path = str(item.GetPath())
            if path not in seen and not item.IsA(UsdVol.Volume):
                seen.add(path)
                yield item


# ---- materials on a mesh --------------------------------------------------------------------

def material_parts(prim) -> Iterator[tuple]:
    """(binding prim, material or None, set of face indices or None) for each material on a mesh.

    None for the faces means the whole mesh. Faces that no materialBind subset claims keep the
    mesh's own material. A face claimed twice goes to the first subset, so nothing is drawn twice.
    """
    own = bound_material(prim)
    subsets = [s for s in UsdShade.MaterialBindingAPI(prim).GetMaterialBindSubsets()
               if s.GetElementTypeAttr().Get() in (None, UsdGeom.Tokens.face)]
    if not subsets:
        yield prim, own, None
        return
    default = Usd.TimeCode.Default()
    left = set(range(len(attr_value(UsdGeom.Mesh(prim).GetFaceVertexCountsAttr(), default) or ())))
    for subset in subsets:
        faces = set(attr_value(subset.GetIndicesAttr(), default) or ()) & left
        if faces:
            left -= faces
            yield subset.GetPrim(), bound_material(subset.GetPrim()) or own, faces
    if left:
        yield prim, own, left


def select_faces(tri_points, tri_corners, tri_faces, faces):
    """The triangles that belong to `faces`; everything when faces is None."""
    if faces is None:
        return tri_points, tri_corners, tri_faces
    keep = [i for i, face in enumerate(tri_faces) if face in faces]
    return [tri_points[i] for i in keep], [tri_corners[i] for i in keep], [tri_faces[i] for i in keep]


def display_color(prim) -> tuple[tuple[float, float, float] | None, bool]:
    """(constant display colour or None, True when it varies over the surface).

    USD draws displayColor only where no material is bound; callers check that first.
    """
    primvar = UsdGeom.PrimvarsAPI(prim).FindPrimvarWithInheritance("displayColor")
    if not primvar or not primvar.HasValue():
        return None, False
    values = primvar.ComputeFlattened() or primvar.ComputeFlattened(Usd.TimeCode.EarliestTime())
    if not values:
        return None, False
    first = values[0]
    varies = any(v != first for v in values)
    return tuple(max(0.0, min(1.0, float(c))) for c in first), varies


def prototype_xform(mesh_prim, proto, tc: Usd.TimeCode) -> Gf.Matrix4d | None:
    """Mesh space to instance space. A PointInstancer applies the prototype root's own transform
    before the instance's, so it belongs in the points. None when it is the identity."""
    to_world = UsdGeom.Xformable(mesh_prim).ComputeLocalToWorldTransform(tc)
    world_to_proto = UsdGeom.Xformable(proto).ComputeLocalToWorldTransform(tc).GetInverse()
    local = to_world * world_to_proto * UsdGeom.Xformable(proto).GetLocalTransformation(tc)
    return None if Gf.IsClose(local, Gf.Matrix4d(1.0), 1e-12) else local


# ---- triangulation ----------------------------------------------------------------------

def _newell(points) -> tuple[float, float, float]:
    nx = ny = nz = 0.0
    for i, a in enumerate(points):
        b = points[i - 1]
        nx += (b[1] - a[1]) * (b[2] + a[2])
        ny += (b[2] - a[2]) * (b[0] + a[0])
        nz += (b[0] - a[0]) * (b[1] + a[1])
    return nx, ny, nz


def _flatten(points):
    """The face projected along its largest normal axis, counter-clockwise in 2D."""
    n = _newell(points)
    axis = max(range(3), key=lambda k: abs(n[k]))
    u, v = [(1, 2), (2, 0), (0, 1)][axis]
    flat = [(p[u], p[v]) for p in points]
    return flat if n[axis] >= 0 else [(-x, y) for x, y in flat]


def _turn(a, b, c) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _face_triangles(points) -> list[tuple[int, int, int]]:
    """Corner triples for one face: a fan when it is convex, ear clipping when it is not."""
    n = len(points)
    fan = [(0, i, i + 1) for i in range(1, n - 1)]
    if n == 4:  # by far the common case: the 0-2 diagonal is wrong only when its two halves face apart
        (ax, ay, az), (bx, by, bz), (cx, cy, cz), (dx, dy, dz) = points
        bx, by, bz, cx, cy, cz, dx, dy, dz = (bx - ax, by - ay, bz - az, cx - ax, cy - ay, cz - az,
                                              dx - ax, dy - ay, dz - az)
        facing = ((by * cz - bz * cy) * (cy * dz - cz * dy) + (bz * cx - bx * cz) * (cz * dx - cx * dz)
                  + (bx * cy - by * cx) * (cx * dy - cy * dx))
        return fan if facing >= 0.0 else [(1, 2, 3), (1, 3, 0)]
    flat = _flatten(points)
    if all(_turn(flat[i - 2], flat[i - 1], flat[i]) >= 0 for i in range(n)):
        return fan
    left, out = list(range(n)), []
    while len(left) > 3:
        for k in range(len(left)):
            i, j, m = left[k - 1], left[k], left[(k + 1) % len(left)]
            a, b, c = flat[i], flat[j], flat[m]
            if _turn(a, b, c) <= 0:
                continue
            if any(flat[p] not in (a, b, c) and _turn(a, b, flat[p]) >= 0
                   and _turn(b, c, flat[p]) >= 0 and _turn(c, a, flat[p]) >= 0 for p in left):
                continue
            out.append((i, j, m))
            left.pop(k)
            break
        else:
            return fan  # self-intersecting or degenerate: no clean answer exists
    return out + [tuple(left)]


def triangulate_corners(counts, indices, reverse: bool = False,
                        points=None) -> tuple[list[int], list[int], list[int]]:
    """(point index, corner index, face index) for every triangle corner.

    With points, a concave face is ear-clipped. Without them every face is a fan.
    """
    tri_points: list[int] = []
    tri_corners: list[int] = []
    tri_faces: list[int] = []
    cursor = 0
    if points is not None:
        points = [(p[0], p[1], p[2]) for p in points]
    n_points = len(points) if points is not None else 0
    indices = [int(i) for i in indices]
    sound = bool(indices) and min(indices) >= 0 and max(indices) < n_points  # asked once, not at every face
    for face, count in enumerate(counts):
        if count == 3:
            triples = ((0, 1, 2),)
        elif count > 3 and points is not None:
            corners = indices[cursor:cursor + count]
            triples = (_face_triangles([points[i] for i in corners])
                       if sound or all(0 <= i < n_points for i in corners)
                       else [(0, i, i + 1) for i in range(1, count - 1)])
        else:
            triples = [(0, i, i + 1) for i in range(1, count - 1)]
        for a, b, c in triples:
            if reverse:
                b, c = c, b
            a, b, c = cursor + a, cursor + b, cursor + c
            tri_corners += (a, b, c)
            tri_points += (indices[a], indices[b], indices[c])
            tri_faces += (face, face, face)
        cursor += count
    return tri_points, tri_corners, tri_faces


def mean_depth(points, tri_points) -> float:
    """How far light travels through a closed shape, on average: four volumes over its area.

    RenderMan traces the real shape. glTF's glass wants one number, and this is the exact mean for any
    convex solid (Cauchy). 0 for an open shape, which has no inside: it is drawn as a thin sheet.
    """
    edges: dict[tuple[int, int], int] = {}
    volume = area = 0.0
    where: dict[tuple, int] = {}  # points at the same place are one point: a cube with split corners is still closed
    weld = [where.setdefault((round(p[0], 6), round(p[1], 6), round(p[2], 6)), i) for i, p in enumerate(points)]
    origin = points[tri_points[0]] if tri_points else None
    for i in range(0, len(tri_points), 3):
        ids = [weld[k] for k in tri_points[i:i + 3]]
        a, b, c = (points[k] - origin for k in ids)
        cross = Gf.Cross(b - a, c - a)
        size = cross.GetLength()
        if size == 0.0:
            continue
        area += size / 2.0
        volume += Gf.Dot(a, Gf.Cross(b, c)) / 6.0
        for u, v in zip(ids, ids[1:] + ids[:1]):
            edges[(u, v)] = edges.get((u, v), 0) + 1
    if not area or any(edges.get((v, u), 0) != n for (u, v), n in edges.items()):
        return 0.0
    return 4.0 * abs(volume) / area
