# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# Copyright (c) 2026 Bangzhen Liu

"""Differentiable forward kinematics, optional pose correctives, and linear blend skinning."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import torch


@dataclass
class SequencePoseModel:
    rest_vertices: torch.Tensor
    faces: torch.Tensor
    skinning_weights: torch.Tensor
    parents: torch.Tensor
    rest_bone_global: torch.Tensor
    pose_bone_global: torch.Tensor
    pose_corrective_basis: Optional[torch.Tensor] = None
    freeze_root_bone: bool = True

    def __post_init__(self):
        self.skinning_weights = self.skinning_weights / self.skinning_weights.sum(
            dim=-1, keepdim=True
        ).clamp_min(1e-8)
        self.parents = self.parents.to(device=self.rest_vertices.device, dtype=torch.long)
        self.rest_bone_global = self.rest_bone_global.to(
            device=self.rest_vertices.device, dtype=self.rest_vertices.dtype
        )
        self.pose_bone_global = self.pose_bone_global.to(
            device=self.rest_vertices.device, dtype=self.rest_vertices.dtype
        )
        if self.pose_corrective_basis is not None:
            self.pose_corrective_basis = self.pose_corrective_basis.to(
                device=self.rest_vertices.device, dtype=self.rest_vertices.dtype
            )
        self.parent_values = tuple(int(p) for p in self.parents.detach().cpu().tolist())
        self.bone_order = tuple(topological_order(self.parent_values))
        self.rest_bone_inverse = torch.linalg.inv(self.rest_bone_global)
        self.rest_local = global_to_local(
            self.rest_bone_global[None], self.parent_values, self.bone_order
        )[0]
        self.pose_local = global_to_local(
            self.pose_bone_global, self.parent_values, self.bone_order
        )
        self.initial_local_pose_rot = self.pose_local[..., :3, :3] @ self.rest_local[
            None, :, :3, :3
        ].transpose(-1, -2)
        self.optimize_mask = torch.ones(
            self.parents.numel(), dtype=self.rest_vertices.dtype, device=self.rest_vertices.device
        )
        if self.freeze_root_bone:
            self.optimize_mask = self.optimize_mask.masked_fill(self.parents < 0, 0.0)

    @property
    def frames(self) -> int:
        return int(self.pose_bone_global.shape[0])

    @property
    def bones(self) -> int:
        return int(self.parents.numel())

    def deform(self, local_delta_axis_angle: torch.Tensor):
        delta = local_delta_axis_angle * self.optimize_mask[None, :, None]
        delta_rot = axis_angle_to_matrix(delta)
        current_pose_rot = delta_rot @ self.initial_local_pose_rot
        local_rot = current_pose_rot @ self.rest_local[None, :, :3, :3]
        local = compose_local_transforms(local_rot, self.pose_local)
        bone_global = local_to_global(local, self.parent_values, self.bone_order)
        skinning_transform = bone_global @ self.rest_bone_inverse[None]
        source_vertices = pose_corrective_source_vertices(
            self.rest_vertices,
            current_pose_rot,
            self.pose_corrective_basis,
        )
        vertices = linear_blend_skinning(source_vertices, self.skinning_weights, skinning_transform)
        return vertices, bone_global


def topological_order(parent_values) -> list[int]:
    if hasattr(parent_values, "detach"):
        parent_values = parent_values.detach().cpu().tolist()
    parent_values = [int(p) for p in parent_values]
    remaining = set(range(len(parent_values)))
    order: list[int] = []
    while remaining:
        progressed = False
        for bone in sorted(remaining):
            parent = parent_values[bone]
            if parent < 0 or parent not in remaining:
                order.append(bone)
                remaining.remove(bone)
                progressed = True
        if not progressed:
            raise ValueError("parents must form an acyclic skeleton tree.")
    return order


def axis_angle_to_matrix(axis_angle: torch.Tensor, eps: float = 1e-8) -> torch.Tensor:
    if axis_angle.shape[-1] != 3:
        raise ValueError("axis_angle must end with 3 values.")

    x, y, z = axis_angle.unbind(dim=-1)
    zeros = torch.zeros_like(x)
    skew = torch.stack(
        [
            zeros,
            -z,
            y,
            z,
            zeros,
            -x,
            -y,
            x,
            zeros,
        ],
        dim=-1,
    ).reshape(axis_angle.shape[:-1] + (3, 3))

    eye = torch.eye(3, dtype=axis_angle.dtype, device=axis_angle.device)
    eye = eye.expand(axis_angle.shape[:-1] + (3, 3))

    angle_sq = (axis_angle * axis_angle).sum(dim=-1, keepdim=True)
    angle = torch.sqrt(angle_sq.clamp_min(eps * eps))
    small = angle_sq < 1e-8

    sin_over_angle = torch.where(
        small,
        1.0 - angle_sq / 6.0 + angle_sq * angle_sq / 120.0,
        torch.sin(angle) / angle,
    )
    one_minus_cos_over_angle_sq = torch.where(
        small,
        0.5 - angle_sq / 24.0 + angle_sq * angle_sq / 720.0,
        (1.0 - torch.cos(angle)) / angle_sq.clamp_min(eps * eps),
    )

    sin_over_angle = sin_over_angle[..., None]
    one_minus_cos_over_angle_sq = one_minus_cos_over_angle_sq[..., None]
    return eye + sin_over_angle * skew + one_minus_cos_over_angle_sq * (skew @ skew)


def global_to_local(transforms: torch.Tensor, parent_values, bone_order=None) -> torch.Tensor:
    """Convert [frames, joints, 4, 4] world matrices to parent-local coordinates."""
    if bone_order is None:
        bone_order = topological_order(parent_values)
    local = torch.empty_like(transforms)
    inverses: dict[int, torch.Tensor] = {}
    for bone in bone_order:
        parent = parent_values[bone]
        if parent < 0:
            local[:, bone] = transforms[:, bone]
        else:
            if parent not in inverses:
                inverses[parent] = torch.linalg.inv(transforms[:, parent])
            local[:, bone] = inverses[parent] @ transforms[:, bone]
    return local


def local_to_global(local: torch.Tensor, parent_values, bone_order=None) -> torch.Tensor:
    """Forward kinematics from parent-local [frames, joints, 4, 4] transforms."""
    if bone_order is None:
        bone_order = topological_order(parent_values)
    world: list[Optional[torch.Tensor]] = [None] * len(parent_values)
    for bone in bone_order:
        parent = parent_values[bone]
        if parent < 0:
            world[bone] = local[:, bone]
        else:
            world[bone] = world[parent] @ local[:, bone]
    return torch.stack(world, dim=1)


def compose_local_transforms(
    local_rotations: torch.Tensor,
    reference_local: torch.Tensor,
) -> torch.Tensor:
    top = torch.cat([local_rotations, reference_local[:, :, :3, 3:]], dim=3)
    return torch.cat([top, reference_local[:, :, 3:, :]], dim=2)


def pose_corrective_source_vertices(
    rest_vertices: torch.Tensor,
    current_pose_rot: torch.Tensor,
    pose_corrective_basis: Optional[torch.Tensor],
) -> torch.Tensor:
    """Apply optional SMPL/SMPL-H pose corrective blendshapes before skinning."""
    if pose_corrective_basis is None:
        return rest_vertices[None].expand(current_pose_rot.shape[0], -1, -1)
    eye = torch.eye(3, dtype=current_pose_rot.dtype, device=current_pose_rot.device)
    pose_feature = (current_pose_rot[:, 1:] - eye).reshape(current_pose_rot.shape[0], -1)
    pose_offsets = pose_feature @ pose_corrective_basis
    return rest_vertices[None] + pose_offsets.reshape(-1, rest_vertices.shape[0], 3)


def linear_blend_skinning(
    source_vertices: torch.Tensor,
    skinning_weights: torch.Tensor,
    skinning_transform: torch.Tensor,
) -> torch.Tensor:
    """Apply per-frame linear blend skinning to [V, 3] or [T, V, 3] source vertices."""
    if source_vertices.ndim == 2:
        source_vertices = source_vertices[None].expand(skinning_transform.shape[0], -1, -1)
    rotations = torch.einsum("vj,tjxy->tvxy", skinning_weights, skinning_transform[:, :, :3, :3])
    translations = torch.einsum("vj,tjx->tvx", skinning_weights, skinning_transform[:, :, :3, 3])
    return torch.einsum("tvxy,tvy->tvx", rotations, source_vertices) + translations
