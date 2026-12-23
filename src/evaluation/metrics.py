# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# Copyright (c) 2026 Bangzhen Liu

"""Quantitative evaluation metrics for Proxyboros (PVR, IFR, SRS, VD, VAD, VAM)."""

from __future__ import annotations

import torch

from src.core.collisions import (
    CollisionContext,
    canonical_pair_ids,
    collision_ignore_pair_ids_from_pairs,
)

METRIC_NAMES = ("PVR", "IFR", "SRS", "VD", "VAD", "VAM")


def compute_vd(vertices: torch.Tensor, reference_vertices: torch.Tensor) -> float:
    """Vertex Discrepancy (VD): mean Euclidean vertex distance between repaired and input meshes."""
    if vertices.shape != reference_vertices.shape:
        raise ValueError("vertices and reference_vertices must have the same shape.")
    if vertices.ndim != 3 or vertices.shape[-1] != 3:
        raise ValueError("vertices must have shape [T, V, 3].")
    vd = torch.linalg.vector_norm(vertices - reference_vertices, dim=-1).mean()
    return float(vd.detach().cpu())


def vertex_accelerations(vertices: torch.Tensor) -> torch.Tensor:
    """Discrete second-order temporal vertex differences with shape [T - 2, V, 3]."""
    if vertices.ndim != 3 or vertices.shape[-1] != 3:
        raise ValueError("vertices must have shape [T, V, 3].")
    if vertices.shape[0] < 3:
        return vertices.new_empty((0, vertices.shape[1], 3))
    return vertices[2:] - 2.0 * vertices[1:-1] + vertices[:-2]


def compute_vad_vam(
    vertices: torch.Tensor,
    reference_vertices: torch.Tensor,
    reference_accelerations: torch.Tensor | None = None,
) -> dict[str, float | None]:
    """Compute Vertex Acceleration Difference (VAD) and Vertex Acceleration Magnitude (VAM)."""
    if vertices.shape != reference_vertices.shape:
        raise ValueError("vertices and reference_vertices must have the same shape.")

    accelerations = vertex_accelerations(vertices)
    if reference_accelerations is None:
        reference_accelerations = vertex_accelerations(reference_vertices)
    if accelerations.shape != reference_accelerations.shape:
        raise ValueError("current and reference accelerations must have the same shape.")

    if accelerations.numel() == 0:
        return {"VAD": None, "VAM": None}

    vad = torch.linalg.vector_norm(accelerations - reference_accelerations, dim=-1).mean()
    vam = torch.linalg.vector_norm(accelerations, dim=-1).mean()
    return {
        "VAD": float(vad.detach().cpu()),
        "VAM": float(vam.detach().cpu()),
    }


def compute_pvr(
    reference_volume: float | None,
    current_volume: float | None,
    epsilon: float = 1e-12,
) -> float | None:
    """Penetration Volume Reduction (PVR): clamp(1 - V_repaired / V_initial, 0, 1)."""
    if reference_volume is None or current_volume is None:
        return None
    if float(reference_volume) <= float(epsilon):
        return None
    return max(0.0, min(1.0, 1.0 - float(current_volume) / float(reference_volume)))


def compute_srs(
    bone_global: torch.Tensor,
    reference_bone_global: torch.Tensor,
) -> float:
    """Skeleton Rotation Similarity (SRS): mean normalized angular similarity across frames and joints."""
    if bone_global.shape != reference_bone_global.shape:
        raise ValueError("bone_global and reference_bone_global must have the same shape.")
    if bone_global.ndim != 4 or bone_global.shape[-2:] != (4, 4):
        raise ValueError("bone_global must have shape [T, J, 4, 4].")

    current_rot = bone_global[..., :3, :3]
    reference_rot = reference_bone_global[..., :3, :3]
    relative_rot = current_rot @ reference_rot.transpose(-1, -2)
    cos_angle = ((relative_rot.diagonal(dim1=-2, dim2=-1).sum(dim=-1) - 1.0) * 0.5).clamp(-1.0, 1.0)
    angle = torch.acos(cos_angle)
    srs = (1.0 - angle / torch.pi).mean()
    return float(srs.detach().cpu())


@torch.no_grad()
def tpose_self_intersection_ignore_pair_ids(
    rest_vertices: torch.Tensor,
    faces: torch.Tensor,
    max_collisions: int = 8,
    collision_context: CollisionContext | None = None,
    ring: int = 0,
) -> torch.Tensor:
    """Return component-aware T-pose ignore face-pair IDs from BVH pairs."""
    context = collision_context or CollisionContext(max_collisions=max_collisions)
    pairs = context.pairs(rest_vertices, faces)
    return collision_ignore_pair_ids_from_pairs(pairs, faces, ring=ring)


@torch.no_grad()
def self_intersection_pair_ids_by_frame(
    vertices: torch.Tensor,
    faces: torch.Tensor,
    ignored_pair_ids: torch.Tensor | None = None,
    max_collisions: int = 8,
    collision_context: CollisionContext | None = None,
) -> list[torch.Tensor]:
    """Return sorted canonical self-intersection face-pair IDs for each frame."""
    context = collision_context or CollisionContext(
        max_collisions=max_collisions,
        ignored_pair_ids=ignored_pair_ids,
    )
    if collision_context is not None and ignored_pair_ids is not None:
        context.set_ignored_pair_ids(ignored_pair_ids)
    faces = faces.to(device=vertices.device, dtype=torch.long)
    face_count = int(faces.shape[0])
    ids_by_frame = []
    for pairs in context.pairs_by_frame(vertices, faces):
        if pairs.numel() == 0:
            ids_by_frame.append(torch.empty(0, dtype=torch.long, device=vertices.device))
            continue
        pair_ids = canonical_pair_ids(pairs.to(dtype=torch.long), face_count)
        ids_by_frame.append(torch.sort(torch.unique(pair_ids)).values)
    return ids_by_frame


def compute_ifr(
    current_pair_ids_by_frame: list[torch.Tensor],
    initial_pair_ids_by_frame: list[torch.Tensor],
    face_count: int,
) -> float | None:
    """Intersecting Face Resolution (IFR): fraction of initially intersecting faces resolved."""
    if len(current_pair_ids_by_frame) != len(initial_pair_ids_by_frame):
        raise ValueError("current and initial collision pair ids must have the same frame count.")

    original_total = 0
    repaired_total = 0
    for current_pair_ids, initial_pair_ids in zip(
        current_pair_ids_by_frame, initial_pair_ids_by_frame
    ):
        current_faces = _pair_ids_to_face_ids(current_pair_ids, face_count)
        initial_faces = _pair_ids_to_face_ids(initial_pair_ids, face_count)
        original_total += int(initial_faces.numel())
        repaired_total += _count_ids_not_in(initial_faces, current_faces)

    if original_total <= 0:
        return None
    return float(repaired_total) / float(original_total)


def _pair_ids_to_face_ids(pair_ids: torch.Tensor, face_count: int) -> torch.Tensor:
    pair_ids = _sorted_unique_ids(pair_ids)
    if pair_ids.numel() == 0:
        return pair_ids
    first = pair_ids // int(face_count)
    second = pair_ids % int(face_count)
    return torch.sort(torch.unique(torch.cat([first, second], dim=0))).values


def _sorted_unique_ids(
    pair_ids: torch.Tensor,
    device: torch.device | None = None,
) -> torch.Tensor:
    pair_ids = pair_ids.to(dtype=torch.long)
    if device is not None:
        pair_ids = pair_ids.to(device=device)
    if pair_ids.numel() == 0:
        return pair_ids.reshape(-1)
    return torch.sort(torch.unique(pair_ids.reshape(-1))).values


def _count_ids_not_in(ids: torch.Tensor, reference_ids: torch.Tensor) -> int:
    if ids.numel() == 0:
        return 0
    if reference_ids.numel() == 0:
        return int(ids.numel())

    reference_ids = reference_ids.to(device=ids.device, dtype=torch.long)
    positions = torch.searchsorted(reference_ids, ids)
    valid_positions = positions < reference_ids.numel()
    safe_positions = positions.clamp(max=max(int(reference_ids.numel()) - 1, 0))
    found = valid_positions & (reference_ids[safe_positions] == ids)
    return int((~found).sum().detach().cpu())


@torch.no_grad()
def compute_repair_metrics(
    vertices: torch.Tensor,
    reference_vertices: torch.Tensor,
    bone_global: torch.Tensor,
    reference_bone_global: torch.Tensor,
    faces: torch.Tensor,
    max_collisions: int = 8,
    ignored_pair_ids: torch.Tensor | None = None,
    initial_pair_ids_by_frame: list[torch.Tensor] | None = None,
    collision_context: CollisionContext | None = None,
    reference_accelerations: torch.Tensor | None = None,
    pvr: float | None = None,
) -> dict[str, float | None]:
    """Compute the 6 paper metrics (PVR, IFR, SRS, VD, VAD, VAM)."""
    vd = compute_vd(vertices, reference_vertices)
    srs = compute_srs(bone_global, reference_bone_global)
    accel = compute_vad_vam(
        vertices,
        reference_vertices,
        reference_accelerations=reference_accelerations,
    )

    ifr: float | None = None
    if initial_pair_ids_by_frame is not None:
        current_pair_ids_by_frame = self_intersection_pair_ids_by_frame(
            vertices,
            faces,
            ignored_pair_ids,
            max_collisions=max_collisions,
            collision_context=collision_context,
        )
        ifr = compute_ifr(
            current_pair_ids_by_frame,
            initial_pair_ids_by_frame,
            int(faces.shape[0]),
        )

    return {
        "PVR": pvr,
        "IFR": ifr,
        "SRS": srs,
        "VD": vd,
        "VAD": accel["VAD"],
        "VAM": accel["VAM"],
    }
