# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# Copyright (c) 2026 Bangzhen Liu

"""Continuous skinning-weight surface partitioning and boundary capping for PVR."""

from __future__ import annotations

import re

import numpy as np


SMPLH_HAND_KEYWORDS = (
    "hand",
    "wrist",
    "thumb",
    "index",
    "middle",
    "ring",
    "pinky",
    "little",
)
SMPLH_TORSO_HEAD_KEYWORDS = ("head", "neck", "collar", "spine", "pelvis")
SMPLH_FOOT_KEYWORDS = ("ankle", "foot")


def compact_bone_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def bone_side(name: str) -> str:
    lower = str(name).lower()
    compact = compact_bone_name(name)
    if compact.startswith("left") or re.search(r"(^|[^a-z0-9])l(eft)?([^a-z0-9]|$)", lower):
        return "left"
    if compact.startswith("right") or re.search(r"(^|[^a-z0-9])r(ight)?([^a-z0-9]|$)", lower):
        return "right"
    side_prefix_targets = SMPLH_HAND_KEYWORDS + SMPLH_TORSO_HEAD_KEYWORDS + SMPLH_FOOT_KEYWORDS
    if compact.startswith("l") and any(compact[1:].startswith(key) for key in side_prefix_targets):
        return "left"
    if compact.startswith("r") and any(compact[1:].startswith(key) for key in side_prefix_targets):
        return "right"
    return ""


def smplh_part_name(bone_name: str) -> str:
    compact = compact_bone_name(bone_name)
    if any(keyword in compact for keyword in SMPLH_TORSO_HEAD_KEYWORDS):
        return "torso_head"

    side = bone_side(bone_name)
    prefix = f"{side}_" if side else ""
    if any(keyword in compact for keyword in SMPLH_HAND_KEYWORDS):
        return f"{prefix}hand"
    if any(keyword in compact for keyword in SMPLH_FOOT_KEYWORDS):
        return f"{prefix}foot"
    return str(bone_name)


def part_groups_for_bones(bone_names, preset: str):
    if preset == "bones":
        groups = [
            {
                "part_index": i,
                "part_name": str(name),
                "source_bone_indices": [i],
                "source_bone_names": [str(name)],
            }
            for i, name in enumerate(bone_names)
        ]
        return list(range(len(groups))), groups
    groups = []
    name_to_index: dict[str, int] = {}
    bone_to_part = []
    for bone_index, bone_name in enumerate(bone_names):
        part_name = smplh_part_name(bone_name)
        if part_name not in name_to_index:
            name_to_index[part_name] = len(groups)
            groups.append(
                {
                    "part_index": len(groups),
                    "part_name": part_name,
                    "source_bone_indices": [],
                    "source_bone_names": [],
                }
            )
        part_index = name_to_index[part_name]
        groups[part_index]["source_bone_indices"].append(bone_index)
        groups[part_index]["source_bone_names"].append(str(bone_name))
        bone_to_part.append(part_index)
    return bone_to_part, groups


def extract_submesh(vertices, faces, face_mask):
    face_mask = np.asarray(face_mask, dtype=bool)
    if face_mask.shape != (len(faces),):
        raise ValueError("face_mask must have shape [F].")

    global_face_indices = np.flatnonzero(face_mask).astype(np.int64)
    if len(global_face_indices) == 0:
        return (
            np.empty((0, 3), dtype=vertices.dtype),
            np.empty((0, 3), dtype=np.int64),
            np.empty((0,), dtype=np.int64),
            global_face_indices,
        )

    selected_faces = faces[global_face_indices]
    global_vertex_indices, inverse = np.unique(selected_faces.reshape(-1), return_inverse=True)
    local_faces = inverse.reshape(selected_faces.shape).astype(np.int64)
    local_vertices = vertices[global_vertex_indices].copy()
    return (
        local_vertices,
        local_faces,
        global_vertex_indices.astype(np.int64),
        global_face_indices,
    )


def vertex_part_weights(weights, groups):
    result = np.zeros((weights.shape[0], len(groups)), dtype=np.float32)
    for group in groups:
        result[:, group["part_index"]] = weights[:, group["source_bone_indices"]].sum(axis=1)
    return result


def face_weight_data(weights, faces, groups):
    face_bone_weights = weights[faces].mean(axis=1)
    part_weights = vertex_part_weights(weights, groups)
    face_part_weights = part_weights[faces].mean(axis=1)
    return {
        "vertex_part_weights": part_weights,
        "bone_weights": face_bone_weights,
        "dominant_bone": face_bone_weights.argmax(axis=1).astype(np.int64),
        "bone_max": face_bone_weights.max(axis=1).astype(np.float32),
        "weights": face_part_weights,
        "dominant": face_part_weights.argmax(axis=1).astype(np.int64),
        "max": face_part_weights.max(axis=1).astype(np.float32),
    }


def make_part(mode, group, vertices, faces, mask):
    part_vertices, part_faces, global_vertices, global_faces = extract_submesh(
        vertices, faces, mask
    )
    vertex_sources = [
        {
            "source_vertex": int(vertex),
            "source_face": None,
            "source_vertices": [int(vertex)],
            "barycentric": [1.0],
            "is_cut_vertex": False,
        }
        for vertex in global_vertices
    ]
    return {
        "mode": mode,
        "bone_index": int(group["part_index"]),
        "bone_name": group["part_name"],
        "source_bone_indices": list(group["source_bone_indices"]),
        "source_bone_names": list(group["source_bone_names"]),
        "vertices": part_vertices,
        "faces": part_faces,
        "global_vertices": global_vertices,
        "global_faces": global_faces,
        "vertex_sources": vertex_sources,
        "face_count": int(len(part_faces)),
        "vertex_count": int(len(part_vertices)),
        "source_face_count": int(len(np.unique(global_faces))),
    }


def make_part_from_arrays(mode, group, vertices, faces, global_faces, vertex_sources=None):
    global_faces = np.asarray(global_faces, dtype=np.int64)
    if vertex_sources is None:
        vertex_sources = []
    return {
        "mode": mode,
        "bone_index": int(group["part_index"]),
        "bone_name": group["part_name"],
        "source_bone_indices": list(group["source_bone_indices"]),
        "source_bone_names": list(group["source_bone_names"]),
        "vertices": vertices,
        "faces": faces,
        "global_vertices": np.empty((0,), dtype=np.int64),
        "global_faces": global_faces,
        "vertex_sources": vertex_sources,
        "face_count": int(len(faces)),
        "vertex_count": int(len(vertices)),
        "source_face_count": int(len(np.unique(global_faces))) if len(global_faces) else 0,
    }


def build_parts(mode, vertices, faces, groups, face_part, assigned=None):
    parts = []
    for group in groups:
        mask = face_part == group["part_index"]
        if assigned is not None:
            mask = mask & assigned
        if np.any(mask):
            parts.append(make_part(mode, group, vertices, faces, mask))
    return parts


def _vertex_source(source_face, source_vertices, barycentric, is_cut_vertex):
    return {
        "source_face": int(source_face),
        "source_vertices": [int(vertex) for vertex in source_vertices],
        "barycentric": [float(value) for value in barycentric],
        "is_cut_vertex": bool(is_cut_vertex),
    }


def clip_triangle_by_scores(triangle_vertices, triangle_scores, eps=1e-8):
    barycentric = np.eye(3, dtype=np.float32)
    polygon = [
        (
            triangle_vertices[i].astype(np.float32),
            triangle_scores[i].astype(np.float32),
            barycentric[i],
            False,
        )
        for i in range(3)
    ]
    for score_index in range(triangle_scores.shape[1]):
        if not polygon:
            break
        clipped = []
        prev_point, prev_scores, prev_barycentric, _ = polygon[-1]
        prev_inside = prev_scores[score_index] >= -eps
        for point, scores, point_barycentric, is_cut_vertex in polygon:
            inside = scores[score_index] >= -eps
            if inside != prev_inside:
                denom = prev_scores[score_index] - scores[score_index]
                t = 0.5 if abs(float(denom)) <= eps else prev_scores[score_index] / denom
                t = float(np.clip(t, 0.0, 1.0))
                clipped.append(
                    (
                        prev_point + t * (point - prev_point),
                        prev_scores + t * (scores - prev_scores),
                        prev_barycentric + t * (point_barycentric - prev_barycentric),
                        True,
                    )
                )
            if inside:
                clipped.append((point, scores, point_barycentric, is_cut_vertex))
            prev_point, prev_scores = point, scores
            prev_barycentric = point_barycentric
            prev_inside = inside
        polygon = clipped
    return polygon


def _append_polygon(
    vertices_out, vertex_sources_out, faces_out, source_faces_out, polygon, source_face, source_verts
):
    if len(polygon) < 3:
        return
    start = len(vertices_out)
    for point, _, barycentric, is_cut_vertex in polygon:
        vertices_out.append(point)
        vertex_sources_out.append(_vertex_source(source_face, source_verts, barycentric, is_cut_vertex))
    for index in range(1, len(polygon) - 1):
        faces_out.append([start, start + index, start + index + 1])
        source_faces_out.append(source_face)


def weld_vertices(vertices, faces, vertex_sources):
    if len(vertices) == 0:
        return vertices, faces, vertex_sources

    remap: dict[tuple, int] = {}
    welded = []
    welded_sources = []
    inverse = np.empty(len(vertices), dtype=np.int64)
    for index, vertex in enumerate(vertices):
        key = tuple(np.round(vertex, 8).tolist())
        if key not in remap:
            remap[key] = len(welded)
            welded.append(vertex)
            welded_sources.append(vertex_sources[index])
        inverse[index] = remap[key]
    return np.asarray(welded, dtype=np.float32), inverse[faces], welded_sources


def triangle_areas(vertices, faces):
    triangles = vertices[faces].astype(np.float64)
    return (
        np.linalg.norm(
            np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]), axis=1
        )
        * 0.5
    )


def split_surface_fans(vertices, faces, sources):
    """Separate face fans meeting only at a vertex before constructing cap loops."""
    output_vertices, output_faces, output_sources = vertices.tolist(), faces.copy(), list(sources)
    incident: list[list[int]] = [[] for _ in vertices]
    for face_id, face in enumerate(faces):
        for vertex in face:
            incident[vertex].append(face_id)
    for vertex, face_ids in enumerate(incident):
        edge_faces: dict[int, list[int]] = {}
        for face_id in face_ids:
            for neighbor in output_faces[face_id]:
                if neighbor != vertex:
                    edge_faces.setdefault(int(neighbor), []).append(face_id)
        remaining, first = set(face_ids), True
        while remaining:
            component, todo = set(), [next(iter(remaining))]
            while todo:
                face_id = todo.pop()
                if face_id in component:
                    continue
                component.add(face_id)
                for neighbor in output_faces[face_id]:
                    if neighbor != vertex:
                        todo.extend(
                            other for other in edge_faces[int(neighbor)] if other not in component
                        )
            remaining -= component
            if not first:
                new_id = len(output_vertices)
                output_vertices.append(vertices[vertex].tolist())
                output_sources.append(sources[vertex])
                for face_id in component:
                    row = output_faces[face_id]
                    row[row == vertex] = new_id
            first = False
    return np.asarray(output_vertices, dtype=np.float32), output_faces, output_sources


def partition_surface(vertices, faces, weights, groups):
    """Argmax iso cutting with deterministic ownership of equal-weight face regions."""
    part_weights = vertex_part_weights(weights, groups)
    buffers = [([], [], [], []) for _ in groups]
    for face_id, face in enumerate(faces):
        scores = part_weights[face]
        active = np.flatnonzero(scores.max(axis=0) > 0)
        guaranteed = scores.min(axis=0).max()
        for index in active:
            if scores[:, index].max() < guaranteed:
                continue
            if any(
                other < index and np.array_equal(scores[:, index], scores[:, other])
                for other in active
            ):
                continue
            others = active[active != index]
            polygon = clip_triangle_by_scores(
                vertices[face], scores[:, index, None] - scores[:, others], eps=0.0
            )
            out_v, out_sources, out_f, out_source_faces = buffers[index]
            _append_polygon(out_v, out_sources, out_f, out_source_faces, polygon, face_id, face)
    parts = []
    source_area = triangle_areas(vertices, faces)
    assigned_area = np.zeros(len(faces), dtype=np.float64)
    for group, (out_v, sources, out_f, source_faces) in zip(groups, buffers):
        if not out_f:
            continue
        v, f, sources = weld_vertices(
            np.asarray(out_v, dtype=np.float32),
            np.asarray(out_f, dtype=np.int64),
            sources,
        )
        source_faces = np.asarray(source_faces, dtype=np.int64)
        areas = triangle_areas(v, f)
        keep = areas > 0
        f, source_faces, areas = f[keep], source_faces[keep], areas[keep]
        if not len(f):
            continue
        used, inverse = np.unique(f, return_inverse=True)
        v, f = v[used], inverse.reshape(-1, 3)
        sources = [sources[i] for i in used]
        v, f, sources = split_surface_fans(v, f, sources)
        part = make_part_from_arrays("argmax", group, v, f, source_faces, sources)
        part["surface_vertex_count"] = len(v)
        part["surface_face_count"] = len(f)
        parts.append(part)
        np.add.at(assigned_area, source_faces, areas)
    tolerance = max(float(source_area.sum()) * 1e-8, 1e-12)
    if not np.allclose(assigned_area, source_area, rtol=2e-4, atol=tolerance):
        raise ValueError("Iso partition lost or duplicated surface area.")
    return parts, {
        "source_area": float(source_area.sum()),
        "partition_area": float(assigned_area.sum()),
        "max_source_face_area_error": float(np.max(np.abs(assigned_area - source_area))),
    }


def build_iso_part(mode, group, vertices, faces, part_weights, threshold=None):
    vertices_out = []
    vertex_sources_out = []
    faces_out = []
    source_faces_out = []
    group_index = group["part_index"]
    other_indices = [i for i in range(part_weights.shape[1]) if i != group_index]

    for source_face, face in enumerate(faces):
        triangle_vertices = vertices[face]
        if mode == "threshold":
            scores = part_weights[face, group_index][:, None] - threshold
        else:
            scores = part_weights[face, group_index][:, None] - part_weights[face][:, other_indices]
        polygon = clip_triangle_by_scores(triangle_vertices, scores)
        _append_polygon(
            vertices_out, vertex_sources_out, faces_out, source_faces_out, polygon, source_face, face
        )

    if not faces_out:
        return None
    part_vertices, part_faces, vertex_sources = weld_vertices(
        np.asarray(vertices_out, dtype=np.float32),
        np.asarray(faces_out, dtype=np.int64),
        vertex_sources_out,
    )
    return make_part_from_arrays(
        mode,
        group,
        part_vertices,
        part_faces,
        np.asarray(source_faces_out, dtype=np.int64),
        vertex_sources,
    )


def build_iso_parts(mode, vertices, faces, groups, part_weights, threshold):
    parts = []
    for group in groups:
        part = build_iso_part(mode, group, vertices, faces, part_weights, threshold)
        if part is not None:
            parts.append(part)
    return parts


def boundary_loops(faces):
    edge_counts: dict[tuple[int, int], int] = {}
    directed_edges = []
    for face in faces:
        for start, end in ((face[0], face[1]), (face[1], face[2]), (face[2], face[0])):
            start = int(start)
            end = int(end)
            key = (start, end) if start < end else (end, start)
            edge_counts[key] = edge_counts.get(key, 0) + 1
            directed_edges.append((start, end))

    boundary_edges = {
        edge
        for edge in directed_edges
        if edge_counts[(edge[0], edge[1]) if edge[0] < edge[1] else (edge[1], edge[0])] == 1
    }
    outgoing: dict[int, list[int]] = {}
    for start, end in boundary_edges:
        outgoing.setdefault(start, []).append(end)

    loops = []
    while boundary_edges:
        start, end = next(iter(boundary_edges))
        boundary_edges.remove((start, end))
        loop = [start, end]
        current = end
        closed = False
        while True:
            candidates = [
                candidate
                for candidate in outgoing.get(current, [])
                if (current, candidate) in boundary_edges
            ]
            if not candidates:
                break
            next_vertex = candidates[0]
            boundary_edges.remove((current, next_vertex))
            if next_vertex == start:
                closed = True
                break
            loop.append(next_vertex)
            current = next_vertex
        loops.append({"vertices": loop, "closed": closed})
    return loops


def cap_part(part):
    if part["face_count"] == 0:
        part["cap_loops"] = []
        part["cap_face_count"] = 0
        part["cap_vertex_count"] = 0
        return part

    vertices = part["vertices"].tolist()
    faces = part["faces"].tolist()
    vertex_sources = list(part["vertex_sources"])
    cap_loops = []
    cap_face_count = 0
    cap_vertex_count = 0

    for loop_index, loop in enumerate(boundary_loops(part["faces"])):
        loop_vertices = loop["vertices"]
        if not loop["closed"] or len(loop_vertices) < 3:
            cap_loops.append(
                {
                    "loop_index": loop_index,
                    "closed": False,
                    "vertex_indices": loop_vertices,
                    "center_vertex_index": None,
                    "cap_faces": [],
                }
            )
            continue

        coordinates = part["vertices"][loop_vertices]
        center = coordinates.mean(axis=0).astype(np.float32)
        center_index = len(vertices)
        vertices.append(center.tolist())
        vertex_sources.append(
            {
                "source_vertex": None,
                "source_face": None,
                "source_vertices": [],
                "barycentric": [],
                "is_cut_vertex": False,
                "is_cap_center": True,
                "center_from_loop_vertices": [int(value) for value in loop_vertices],
            }
        )
        cap_faces = []
        for index, current in enumerate(loop_vertices):
            next_vertex = loop_vertices[(index + 1) % len(loop_vertices)]
            cap_face = [center_index, int(next_vertex), int(current)]
            faces.append(cap_face)
            cap_faces.append(cap_face)
        cap_loops.append(
            {
                "loop_index": loop_index,
                "closed": True,
                "vertex_indices": [int(value) for value in loop_vertices],
                "center_vertex_index": int(center_index),
                "cap_faces": cap_faces,
            }
        )
        cap_face_count += len(cap_faces)
        cap_vertex_count += 1

    part["vertices"] = np.asarray(vertices, dtype=np.float32)
    part["faces"] = np.asarray(faces, dtype=np.int64)
    part["vertex_sources"] = vertex_sources
    part["vertex_count"] = int(len(part["vertices"]))
    part["face_count"] = int(len(part["faces"]))
    part["cap_loops"] = cap_loops
    part["cap_face_count"] = int(cap_face_count)
    part["cap_vertex_count"] = int(cap_vertex_count)
    return part
