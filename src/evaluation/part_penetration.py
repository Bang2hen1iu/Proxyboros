# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# Copyright (c) 2026 Bangzhen Liu

"""Volumetric part-penetration estimation for Penetration Volume Reduction (PVR)."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
import hashlib
from itertools import combinations
import multiprocessing as mp
import os
import time
from types import SimpleNamespace

import numpy as np
from scipy.spatial import cKDTree
import torch

from src.core.collisions import CollisionContext
from src.core.io import quad_to_tri
from .skinning_partition import (
    build_iso_parts,
    build_parts,
    cap_part,
    face_weight_data,
    part_groups_for_bones,
    partition_surface,
)


_WORKER_TEMPLATE = None
_WORKER_ARGS = None
_WORKER_VOXEL_SIZE = None
_WORKER_BVH_DEVICE = None
_PART_CONTEXT_CACHE: dict = {}
_PART_CONTEXT_CACHE_LIMIT = 4


def _import_open3d():
    try:
        import open3d as o3d
    except ImportError as exc:
        raise ImportError(
            "inside_backend='open3d' requires Open3D (`pip install open3d`). "
            "Use `--inside-backend numpy` to run without Open3D."
        ) from exc
    return o3d


def resolve_inside_backend(requested: str) -> str:
    if requested == "auto":
        try:
            import open3d  # noqa: F401
        except ImportError:
            return "numpy"
        return "open3d"
    if requested not in ("numpy", "open3d"):
        raise ValueError("inside_backend must be 'auto', 'numpy', or 'open3d'.")
    if requested == "open3d":
        _import_open3d()
    return requested


def init_frame_worker(template, args, voxel_size, bvh_device):
    global _WORKER_TEMPLATE, _WORKER_ARGS, _WORKER_VOXEL_SIZE, _WORKER_BVH_DEVICE
    set_cuda_device(bvh_device)
    _WORKER_TEMPLATE = template
    _WORKER_ARGS = args
    _WORKER_VOXEL_SIZE = voxel_size
    _WORKER_BVH_DEVICE = bvh_device


def evaluate_frame_vertices_worker(index_name_vertices):
    index, frame_name, vertices = index_name_vertices
    if getattr(_WORKER_ARGS, "profile", False):
        _WORKER_ARGS.profile_times = {}
        _WORKER_ARGS.profile_counts = {}
    frame_start = time.perf_counter()
    if getattr(_WORKER_ARGS, "timing", False):
        print(
            f"[timing] {_WORKER_ARGS.timing_label}: worker pid={os.getpid()} start {frame_name}",
            flush=True,
        )
    result = evaluate_frame_vertices(
        frame_name,
        vertices,
        _WORKER_TEMPLATE,
        _WORKER_ARGS,
        _WORKER_VOXEL_SIZE,
        _WORKER_BVH_DEVICE,
    )
    if getattr(_WORKER_ARGS, "timing", False):
        elapsed = time.perf_counter() - frame_start
        print(
            f"[timing] {_WORKER_ARGS.timing_label}: worker pid={os.getpid()} done {frame_name} {elapsed:.3f}s",
            flush=True,
        )
    return index, result, dict(_WORKER_ARGS.profile_times), dict(_WORKER_ARGS.profile_counts)


def evaluate_frame_vertices_thread(index, frame_name, vertices, template, args, voxel_size, bvh_device):
    thread_args = SimpleNamespace(**vars(args))
    if getattr(thread_args, "profile", False):
        thread_args.profile_times = {}
        thread_args.profile_counts = {}
    frame_start = time.perf_counter()
    if getattr(thread_args, "timing", False):
        print(f"[timing] {thread_args.timing_label}: thread start {frame_name}", flush=True)
    result = evaluate_frame_vertices(
        frame_name, vertices, template, thread_args, voxel_size, bvh_device
    )
    if getattr(thread_args, "timing", False):
        elapsed = time.perf_counter() - frame_start
        print(
            f"[timing] {thread_args.timing_label}: thread done {frame_name} {elapsed:.3f}s",
            flush=True,
        )
    return index, result, dict(thread_args.profile_times), dict(thread_args.profile_counts)


def to_bone_names(values):
    names = np.asarray(values).tolist()
    if not isinstance(names, list):
        names = [names]
    return [
        name.decode("utf-8", errors="replace") if isinstance(name, bytes) else str(name)
        for name in names
    ]


def profile_add(args, key, seconds):
    if getattr(args, "profile", False):
        args.profile_times[key] = args.profile_times.get(key, 0.0) + float(seconds)


def profile_count(args, key, count=1):
    if getattr(args, "profile", False):
        args.profile_counts[key] = args.profile_counts.get(key, 0) + int(count)


def profile_merge(args, times, counts):
    if not getattr(args, "profile", False):
        return
    for key, value in times.items():
        args.profile_times[key] = args.profile_times.get(key, 0.0) + float(value)
    for key, value in counts.items():
        args.profile_counts[key] = args.profile_counts.get(key, 0) + int(value)


def _array_fingerprint(array):
    array = np.ascontiguousarray(array)
    digest = hashlib.blake2b(digest_size=16)
    digest.update(array.dtype.str.encode("utf-8"))
    digest.update(np.asarray(array.shape, dtype=np.int64).tobytes())
    digest.update(array.tobytes())
    return array.dtype.str, tuple(array.shape), digest.hexdigest()


def _fresh_part_context(context):
    args = SimpleNamespace(**vars(context["args"]))
    args.profile = False
    args.timing = False
    args.timing_label = "part penetration"
    args.profile_times = {}
    args.profile_counts = {}
    return {
        "template": context["template"],
        "args": args,
        "voxel_size": context["voxel_size"],
        "bvh_device": context["bvh_device"],
        "metadata": dict(context["metadata"]),
    }


def prepare_part_rebuild(part):
    source_rows = []
    weight_rows = []
    output_indices = []
    cap_centers = []
    max_source_count = 0

    for output_index, source in enumerate(part["vertex_sources"]):
        if source.get("is_cap_center", False):
            cap_centers.append(
                (int(output_index), np.asarray(source["center_from_loop_vertices"], dtype=np.int64))
            )
            continue
        source_vertices = np.asarray(source["source_vertices"], dtype=np.int64)
        barycentric = np.asarray(source["barycentric"], dtype=np.float32)
        if len(source_vertices) == 0 or len(source_vertices) != len(barycentric):
            raise ValueError("part vertex source has invalid source_vertices/barycentric data.")
        source_rows.append(source_vertices)
        weight_rows.append(barycentric)
        output_indices.append(int(output_index))
        max_source_count = max(max_source_count, len(source_vertices))

    source_indices = np.zeros((len(source_rows), max_source_count), dtype=np.int64)
    source_weights = np.zeros((len(weight_rows), max_source_count), dtype=np.float32)
    for row_index, (source_vertices, barycentric) in enumerate(zip(source_rows, weight_rows)):
        count = len(source_vertices)
        source_indices[row_index, :count] = source_vertices
        source_weights[row_index, :count] = barycentric

    part["_rebuild"] = {
        "vertex_count": len(part["vertex_sources"]),
        "output_indices": np.asarray(output_indices, dtype=np.int64),
        "source_indices": source_indices,
        "source_weights": source_weights,
        "cap_centers": cap_centers,
    }
    return part


def numpy_array(value, dtype):
    if hasattr(value, "detach"):
        value = value.detach().cpu().numpy()
    return np.asarray(value, dtype=dtype)


def resolve_bvh_device(requested):
    requested = str(requested)
    if requested == "cuda" or requested.startswith("cuda:"):
        if not torch.cuda.is_available():
            raise RuntimeError("CUDA was requested for BVH candidates, but torch.cuda is unavailable.")
        return requested
    if requested == "auto" and torch.cuda.is_available():
        return "cuda"
    if requested not in ("auto", "cpu"):
        raise ValueError("bvh_device must be 'auto', 'cpu', 'cuda', or 'cuda:N'.")
    return "cpu"


def set_cuda_device(device):
    if device is None:
        return
    device = str(device)
    if not device.startswith("cuda") or not torch.cuda.is_available():
        return
    if ":" in device:
        torch.cuda.set_device(int(device.split(":", 1)[1]))


def build_part_penetration_context(
    rest_vertices,
    faces,
    skinning_weights,
    bone_names,
    *,
    part_preset="smplh",
    cut_mode="iso",
    threshold=0.5,
    voxel_resolution=160.0,
    voxel_size=None,
    max_points_per_pair=200000,
    min_overlap_volume=0.0,
    candidate_mode="aabb",
    bvh_device="auto",
    bvh_max_collisions=32,
    compute_depth=False,
    inside_backend="auto",
    inside_threads=1,
    workers=1,
    parallel_backend="auto",
    mp_start_method="spawn",
):
    vertices = numpy_array(rest_vertices, np.float32)
    faces = numpy_array(faces, np.int64)
    weights = numpy_array(skinning_weights, np.float32)
    bone_names = to_bone_names(bone_names)

    if vertices.ndim != 2 or vertices.shape[-1] != 3:
        raise ValueError("rest_vertices must have shape [V, 3].")
    if faces.ndim != 2 or faces.shape[-1] not in (3, 4):
        raise ValueError("faces must have shape [F, 3] or [F, 4].")
    if faces.shape[-1] == 4:
        faces = quad_to_tri(faces)
    if weights.shape != (vertices.shape[0], len(bone_names)):
        raise ValueError("skinning_weights must have shape [V, bone_count].")
    if part_preset not in ("bones", "smplh"):
        raise ValueError("part_preset must be 'bones' or 'smplh'.")
    if cut_mode not in ("face", "iso"):
        raise ValueError("cut_mode must be 'face' or 'iso'.")
    if candidate_mode not in ("aabb", "bvh"):
        raise ValueError("candidate_mode must be 'aabb' or 'bvh'.")
    if parallel_backend not in ("auto", "thread", "process"):
        raise ValueError("parallel_backend must be 'auto', 'thread', or 'process'.")
    if mp_start_method not in ("spawn", "fork", "forkserver"):
        raise ValueError("mp_start_method must be 'spawn', 'fork', or 'forkserver'.")

    weights = weights / np.clip(weights.sum(axis=1, keepdims=True), 1e-8, None)
    if voxel_size is None:
        if float(voxel_resolution) <= 0:
            raise ValueError("voxel_resolution must be positive.")
        bbox_diag = float(np.linalg.norm(vertices.max(axis=0) - vertices.min(axis=0)))
        voxel_size = bbox_diag / float(voxel_resolution)
    else:
        voxel_size = float(voxel_size)
    if voxel_size <= 0:
        raise ValueError("voxel size must be positive.")

    inside_backend = resolve_inside_backend(inside_backend)
    resolved_bvh_device = resolve_bvh_device(bvh_device) if candidate_mode == "bvh" else None
    cache_key = (
        _array_fingerprint(vertices),
        _array_fingerprint(faces),
        _array_fingerprint(weights),
        tuple(bone_names),
        part_preset,
        cut_mode,
        float(threshold),
        None if voxel_resolution is None else float(voxel_resolution),
        float(voxel_size),
        int(max_points_per_pair),
        float(min_overlap_volume),
        candidate_mode,
        resolved_bvh_device,
        int(bvh_max_collisions),
        bool(compute_depth),
        inside_backend,
        int(inside_threads),
        int(workers),
        parallel_backend,
        mp_start_method,
    )
    cached = _PART_CONTEXT_CACHE.get(cache_key)
    if cached is not None:
        return _fresh_part_context(cached)

    _, groups = part_groups_for_bones(bone_names, part_preset)
    face_data = face_weight_data(weights, faces, groups)
    if cut_mode == "iso" and part_preset == "bones":
        parts, _ = partition_surface(vertices, faces, weights, groups)
    elif cut_mode == "iso":
        parts = build_iso_parts(
            "argmax", vertices, faces, groups, face_data["vertex_part_weights"], threshold
        )
    else:
        parts = build_parts("argmax", vertices, faces, groups, face_data["dominant"])
    for part in parts:
        cap_part(part)
        prepare_part_rebuild(part)

    args = SimpleNamespace(
        max_points_per_pair=max_points_per_pair,
        min_overlap_volume=min_overlap_volume,
        candidate_mode=candidate_mode,
        bvh_max_collisions=bvh_max_collisions,
        no_depth=not compute_depth,
        profile=False,
        timing=False,
        timing_label="part penetration",
        profile_times={},
        profile_counts={},
        workers=workers,
        inside_backend=inside_backend,
        inside_threads=inside_threads,
        parallel_backend=parallel_backend,
        mp_start_method=mp_start_method,
    )
    template = {
        "vertices": vertices,
        "faces": faces,
        "parts": parts,
        "groups": groups,
        "bone_names": bone_names,
    }
    context = {
        "template": template,
        "args": args,
        "voxel_size": voxel_size,
        "bvh_device": resolved_bvh_device,
        "metadata": {
            "part_preset": part_preset,
            "cut_mode": cut_mode,
            "threshold": float(threshold),
            "voxel_size": float(voxel_size),
            "voxel_resolution": None if voxel_resolution is None else float(voxel_resolution),
            "max_points_per_pair": int(max_points_per_pair),
            "min_overlap_volume": float(min_overlap_volume),
            "candidate_mode": candidate_mode,
            "bvh_device": resolved_bvh_device,
            "bvh_max_collisions": int(bvh_max_collisions),
            "depth_enabled": bool(compute_depth),
            "inside_backend": inside_backend,
            "inside_threads": int(inside_threads),
            "workers": int(workers),
            "parallel_backend": parallel_backend,
            "mp_start_method": mp_start_method,
            "part_count": int(len(parts)),
        },
    }
    if cache_key not in _PART_CONTEXT_CACHE and len(_PART_CONTEXT_CACHE) >= _PART_CONTEXT_CACHE_LIMIT:
        _PART_CONTEXT_CACHE.pop(next(iter(_PART_CONTEXT_CACHE)))
    _PART_CONTEXT_CACHE[cache_key] = context
    return _fresh_part_context(context)


def rebuild_part_vertices(part, frame_vertices):
    compiled = part.get("_rebuild")
    if compiled is None:
        compiled = prepare_part_rebuild(part)["_rebuild"]

    rebuilt = np.empty((compiled["vertex_count"], 3), dtype=np.float32)
    source_indices = compiled["source_indices"]
    if len(source_indices) > 0:
        points = frame_vertices[source_indices]
        weighted = points * compiled["source_weights"][:, :, None]
        rebuilt[compiled["output_indices"]] = weighted.sum(axis=1)
    for output_index, loop_indices in compiled["cap_centers"]:
        rebuilt[output_index] = rebuilt[loop_indices].mean(axis=0)
    return rebuilt


def rebuild_parts(parts, frame_vertices):
    return [
        {
            "name": part["bone_name"],
            "vertices": rebuild_part_vertices(part, frame_vertices),
            "faces": part["faces"],
        }
        for part in parts
    ]


def bvh_candidate_pairs(parts, max_collisions, device):
    vertices = []
    faces = []
    face_part_ids = []
    vertex_offset = 0
    for part_id, part in enumerate(parts):
        part_faces = part["faces"]
        if len(part_faces) == 0:
            continue
        vertices.append(part["vertices"])
        faces.append(part_faces + vertex_offset)
        face_part_ids.extend([part_id] * len(part_faces))
        vertex_offset += len(part["vertices"])
    if not faces:
        return []

    vertices_tensor = torch.as_tensor(np.concatenate(vertices, axis=0), dtype=torch.float32, device=device)
    faces_tensor = torch.as_tensor(np.concatenate(faces, axis=0), dtype=torch.long, device=device)
    face_part_ids = np.asarray(face_part_ids, dtype=np.int64)
    face_pairs = CollisionContext(max_collisions=max_collisions).pairs(vertices_tensor, faces_tensor)

    pairs = set()
    for first, second in face_pairs.detach().cpu().numpy():
        first_part = int(face_part_ids[int(first)])
        second_part = int(face_part_ids[int(second)])
        if first_part != second_part:
            pairs.add((min(first_part, second_part), max(first_part, second_part)))
    return sorted(pairs)


def candidate_pairs(parts, args, bvh_device):
    if args.candidate_mode == "bvh":
        return bvh_candidate_pairs(parts, args.bvh_max_collisions, bvh_device)
    return combinations(range(len(parts)), 2)


def overlap_aabb(a_vertices, b_vertices):
    lower = np.maximum(a_vertices.min(axis=0), b_vertices.min(axis=0))
    upper = np.minimum(a_vertices.max(axis=0), b_vertices.max(axis=0))
    if np.any(upper <= lower):
        return None
    return lower, upper


def sample_points(lower, upper, voxel_size, max_points):
    coords = [
        np.arange(lower[axis] + voxel_size * 0.5, upper[axis], voxel_size) for axis in range(3)
    ]
    total = int(np.prod([len(values) for values in coords]))
    if total == 0:
        return np.empty((0, 3), dtype=np.float32), voxel_size
    if total > max_points:
        scale = (float(total) / float(max_points)) ** (1.0 / 3.0)
        return sample_points(lower, upper, voxel_size * scale, max_points)
    grid = np.meshgrid(coords[0], coords[1], coords[2], indexing="ij")
    points = np.stack([axis.reshape(-1) for axis in grid], axis=1)
    return points.astype(np.float32), voxel_size


def points_inside_mesh(points, vertices, faces, chunk_size=4096):
    if len(points) == 0 or len(faces) == 0:
        return np.zeros(len(points), dtype=bool)

    triangles = vertices[faces]
    v0 = triangles[:, 0]
    edge1 = triangles[:, 1] - v0
    edge2 = triangles[:, 2] - v0
    direction = np.array([1.0, 0.0, 0.0], dtype=np.float32)
    h = np.cross(np.broadcast_to(direction, edge2.shape), edge2)
    a = np.einsum("ij,ij->i", edge1, h)
    valid = np.abs(a) > 1e-8
    inv_a = np.zeros_like(a)
    inv_a[valid] = 1.0 / a[valid]
    inside = np.zeros(len(points), dtype=bool)

    for start in range(0, len(points), chunk_size):
        chunk = points[start : start + chunk_size]
        s = chunk[:, None, :] - v0[None, :, :]
        u = inv_a[None, :] * np.einsum("pti,ti->pt", s, h)
        q = np.cross(s, edge1[None, :, :])
        v = inv_a[None, :] * q[:, :, 0]
        t = inv_a[None, :] * np.einsum("ti,pti->pt", edge2, q)
        hits = (
            valid[None, :] & (u >= 0.0) & (v >= 0.0) & ((u + v) <= 1.0) & (t > 1e-7)
        )
        inside[start : start + len(chunk)] = (hits.sum(axis=1) % 2) == 1
    return inside


def build_open3d_scene(vertices, faces):
    o3d = _import_open3d()
    mesh = o3d.t.geometry.TriangleMesh()
    mesh.vertex["positions"] = o3d.core.Tensor(np.asarray(vertices, dtype=np.float32))
    mesh.triangle["indices"] = o3d.core.Tensor(np.asarray(faces, dtype=np.int32))
    scene = o3d.t.geometry.RaycastingScene()
    scene.add_triangles(mesh)
    return scene


def build_inside_contexts(parts, args):
    if args.inside_backend == "numpy":
        return [None] * len(parts)
    if args.inside_backend == "open3d":
        return [build_open3d_scene(part["vertices"], part["faces"]) for part in parts]
    raise ValueError(f"Unknown inside backend: {args.inside_backend}")


def points_inside_part(points, part, context, args):
    if args.inside_backend == "numpy":
        return points_inside_mesh(points, part["vertices"], part["faces"])
    if args.inside_backend == "open3d":
        if len(points) == 0:
            return np.zeros(0, dtype=bool)
        o3d = _import_open3d()
        query = o3d.core.Tensor(np.asarray(points, dtype=np.float32))
        return (
            np.asarray(context.compute_occupancy(query, nthreads=int(args.inside_threads)).numpy())
            > 0.5
        )
    raise ValueError(f"Unknown inside backend: {args.inside_backend}")


def estimate_pair_overlap(
    part_a, part_b, voxel_size, max_points, tree_a=None, tree_b=None, context_a=None, context_b=None, args=None
):
    pair_start = time.perf_counter()
    overlap = overlap_aabb(part_a["vertices"], part_b["vertices"])
    if overlap is None:
        profile_count(args, "aabb_rejected_pairs")
        profile_add(args, "pair_overlap", time.perf_counter() - pair_start)
        return None
    sample_start = time.perf_counter()
    points, used_voxel = sample_points(overlap[0], overlap[1], voxel_size, max_points)
    profile_add(args, "sample_points", time.perf_counter() - sample_start)
    profile_count(args, "sampled_points", len(points))
    if len(points) == 0:
        profile_add(args, "pair_overlap", time.perf_counter() - pair_start)
        return None

    inside_start = time.perf_counter()
    inside_a = points_inside_part(points, part_a, context_a, args)
    profile_add(args, "inside_mesh", time.perf_counter() - inside_start)
    profile_count(args, "inside_mesh_calls")
    if not np.any(inside_a):
        profile_add(args, "pair_overlap", time.perf_counter() - pair_start)
        return None
    candidate_points = points[inside_a]
    profile_count(args, "inside_a_points", len(candidate_points))
    inside_start = time.perf_counter()
    inside_b = points_inside_part(candidate_points, part_b, context_b, args)
    profile_add(args, "inside_mesh", time.perf_counter() - inside_start)
    profile_count(args, "inside_mesh_calls")
    overlap_points = candidate_points[inside_b]
    profile_count(args, "overlap_points", len(overlap_points))
    if len(overlap_points) == 0:
        profile_add(args, "pair_overlap", time.perf_counter() - pair_start)
        return None

    volume = float(len(overlap_points) * used_voxel**3)
    if tree_a is None or tree_b is None:
        profile_add(args, "pair_overlap", time.perf_counter() - pair_start)
        return {
            "volume": volume,
            "sample_count": int(len(overlap_points)),
            "voxel_size": float(used_voxel),
            "mean_depth": 0.0,
            "max_depth": 0.0,
            "depth_skipped": True,
        }
    depth_start = time.perf_counter()
    depth_samples = np.minimum(
        tree_a.query(overlap_points, workers=-1)[0],
        tree_b.query(overlap_points, workers=-1)[0],
    )
    profile_add(args, "depth_query", time.perf_counter() - depth_start)
    profile_add(args, "pair_overlap", time.perf_counter() - pair_start)
    return {
        "volume": volume,
        "sample_count": int(len(overlap_points)),
        "voxel_size": float(used_voxel),
        "mean_depth": float(depth_samples.mean()),
        "max_depth": float(depth_samples.max()),
    }


def evaluate_frame_vertices(frame_name, vertices, template, args, voxel_size, bvh_device):
    frame_start = time.perf_counter()
    vertices = np.asarray(vertices, dtype=np.float32)
    if vertices.shape != template["vertices"].shape:
        raise ValueError(f"{frame_name} vertex count does not match template.")
    rebuild_start = time.perf_counter()
    parts = rebuild_parts(template["parts"], vertices)
    profile_add(args, "rebuild_parts", time.perf_counter() - rebuild_start)
    inside_context_start = time.perf_counter()
    inside_contexts = build_inside_contexts(parts, args)
    profile_add(args, "build_inside", time.perf_counter() - inside_context_start)
    trees = None if args.no_depth else [cKDTree(part["vertices"]) for part in parts]

    pairs = []
    total_volume = 0.0
    max_depth = 0.0
    frame_candidate_pairs = list(candidate_pairs(parts, args, bvh_device))
    profile_count(args, "candidate_pair_count", len(frame_candidate_pairs))
    for index_a, index_b in frame_candidate_pairs:
        profile_count(args, "evaluated_pair_count")
        overlap = estimate_pair_overlap(
            parts[index_a],
            parts[index_b],
            voxel_size,
            args.max_points_per_pair,
            None if trees is None else trees[index_a],
            None if trees is None else trees[index_b],
            inside_contexts[index_a],
            inside_contexts[index_b],
            args,
        )
        if overlap is None or overlap["volume"] <= args.min_overlap_volume:
            continue
        profile_count(args, "overlapping_pair_count")
        total_volume += overlap["volume"]
        max_depth = max(max_depth, overlap["max_depth"])
        pairs.append({"part_a": parts[index_a]["name"], "part_b": parts[index_b]["name"], **overlap})
    profile_add(args, "frame_total", time.perf_counter() - frame_start)
    return {
        "frame": str(frame_name),
        "penetration_volume": total_volume,
        "max_penetration_depth": max_depth,
        "intersecting_pair_count": len(pairs),
        "intersecting_pairs": pairs,
    }


def evaluate_sequence_vertices(label, vertices_sequence, context):
    vertices_sequence = numpy_array(vertices_sequence, np.float32)
    if vertices_sequence.ndim != 3 or vertices_sequence.shape[-1] != 3:
        raise ValueError("vertices must have shape [T, V, 3].")

    template = context["template"]
    args = context["args"]
    voxel_size = context["voxel_size"]
    bvh_device = context["bvh_device"]
    args.profile_times = {}
    args.profile_counts = {}

    start_time = time.perf_counter()
    frame_items = [
        (index, f"frame_{index:06d}", vertices_sequence[index])
        for index in range(vertices_sequence.shape[0])
    ]
    results = [None] * len(frame_items)
    workers = max(int(getattr(args, "workers", 1)), 1)
    workers = min(workers, len(frame_items)) if frame_items else 1
    parallel_backend = "process" if args.parallel_backend == "auto" else args.parallel_backend

    if workers <= 1:
        for index, frame_name, frame_vertices in frame_items:
            results[index] = evaluate_frame_vertices(
                frame_name, frame_vertices, template, args, voxel_size, bvh_device
            )
    elif parallel_backend == "process":
        with ProcessPoolExecutor(
            max_workers=workers,
            mp_context=mp.get_context(args.mp_start_method),
            initializer=init_frame_worker,
            initargs=(template, args, voxel_size, bvh_device),
        ) as executor:
            futures = [executor.submit(evaluate_frame_vertices_worker, item) for item in frame_items]
            for future in as_completed(futures):
                index, frame_result, worker_times, worker_counts = future.result()
                results[index] = frame_result
                profile_merge(args, worker_times, worker_counts)
    elif parallel_backend == "thread":
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [
                executor.submit(
                    evaluate_frame_vertices_thread,
                    index,
                    frame_name,
                    frame_vertices,
                    template,
                    args,
                    voxel_size,
                    bvh_device,
                )
                for index, frame_name, frame_vertices in frame_items
            ]
            for future in as_completed(futures):
                index, frame_result, worker_times, worker_counts = future.result()
                results[index] = frame_result
                profile_merge(args, worker_times, worker_counts)
    else:
        raise ValueError(f"Unknown parallel backend: {parallel_backend}")

    profile_add(args, f"{label}_sequence", time.perf_counter() - start_time)
    profile_count(args, f"{label}_frame_count", len(frame_items))
    return results


def summarize_sequence(frames):
    volumes = [float(frame["penetration_volume"]) for frame in frames]
    pair_counts = [int(frame["intersecting_pair_count"]) for frame in frames]
    total = sum(volumes)
    return {
        "frame_count": len(frames),
        "penetration_volume_total": total,
        "penetration_volume_mean": total / len(frames) if frames else 0.0,
        "penetration_volume_max": max(volumes, default=0.0),
        "penetration_volume_p95": float(np.percentile(volumes, 95)) if volumes else 0.0,
        "penetrating_part_pair_count_total": sum(pair_counts),
        "penetrating_part_pair_count_max_frame": max(pair_counts, default=0),
        "penetrating_frame_count": sum(1 for volume in volumes if volume > 0.0),
        "penetrating_frame_ratio": (
            sum(1 for volume in volumes if volume > 0.0) / len(frames) if frames else 0.0
        ),
        "max_penetration_depth": max((frame["max_penetration_depth"] for frame in frames), default=0.0),
    }


def compute_part_penetration_sequence(vertices, context):
    frames = evaluate_sequence_vertices("sequence", vertices, context)
    result = {
        "summary": summarize_sequence(frames),
        "frames": frames,
        "metadata": dict(context["metadata"]),
    }
    args = context["args"]
    if getattr(args, "profile", False):
        result["profile"] = {
            "times_sec": dict(sorted(args.profile_times.items())),
            "counts": dict(sorted(args.profile_counts.items())),
        }
    return result
