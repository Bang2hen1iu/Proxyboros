# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# Copyright (c) 2026 Bangzhen Liu

"""Rig-Space Proxy-Guided Pose Adaptation (PGPA) with B-spline pose controls."""

from __future__ import annotations

import math

import torch


def sequence_vertex_normals(
    vertices: torch.Tensor,
    faces: torch.Tensor,
    eps: float = 1e-8,
) -> torch.Tensor:
    faces = torch.as_tensor(faces, dtype=torch.long, device=vertices.device)
    triangles = vertices[:, faces]
    raw = torch.cross(
        triangles[:, :, 1] - triangles[:, :, 0],
        triangles[:, :, 2] - triangles[:, :, 0],
        dim=-1,
    )
    raw_norm = raw.norm(dim=-1, keepdim=True)
    face_normals = raw / raw_norm.clamp_min(eps)
    weighted = face_normals * (0.5 * raw_norm)

    vertex_normals = torch.zeros_like(vertices)
    for corner in range(3):
        vertex_normals.index_add_(1, faces[:, corner], weighted)
    return vertex_normals / vertex_normals.norm(dim=-1, keepdim=True).clamp_min(eps)


def root_relative_joint_positions(
    transforms: torch.Tensor,
    parents: torch.Tensor,
) -> torch.Tensor:
    """Return non-root joint positions relative to the skeleton root joint."""
    roots = torch.nonzero(parents < 0, as_tuple=False).flatten()
    if int(roots.numel()) == 0:
        raise ValueError("Skeleton parents must include at least one root with parent < 0.")
    root = int(roots[0].item())
    positions = transforms[..., :3, 3]
    relative = positions - positions[:, root : root + 1]
    non_root_mask = parents >= 0
    if not bool(non_root_mask.any()):
        return relative[:, :0]
    return relative[:, non_root_mask]


def surface_aware_guidance_loss(
    vertices: torch.Tensor,
    proxy: torch.Tensor,
    faces: torch.Tensor,
    target_normals: torch.Tensor,
    eps: float = 1e-8,
) -> torch.Tensor:
    """Surface-Aware Guidance (L_sag): symmetric point-to-plane with detached source normals."""
    source_normals = sequence_vertex_normals(vertices.detach(), faces, eps)
    residual = ((vertices - proxy) * (source_normals + target_normals)).sum(dim=-1)
    return residual.square().mean()


def pose_regularization_loss(
    bone_transforms: torch.Tensor,
    reference_relative_joints: torch.Tensor,
    parents: torch.Tensor,
) -> torch.Tensor:
    """Root-Relative Joint Regularization (L_pose)."""
    if reference_relative_joints.shape[1] == 0:
        return bone_transforms.new_zeros(())
    joint_error = root_relative_joint_positions(bone_transforms, parents) - reference_relative_joints
    return joint_error.square().sum(dim=-1).mean()


def rig_space_learning_rate(step: int, config: dict) -> float:
    """Zero-based round index with constant hold followed by cosine decay."""
    start = float(config["rig_space_lr"])
    hold = int(config["rig_space_lr_hold_rounds"])
    total = int(config["num_iters"])
    if step < hold or total == 1:
        return start
    end = float(config["rig_space_lr_end"])
    progress = (step - hold + 1) / (total - hold) if hold else step / (total - 1)
    return end + 0.5 * (start - end) * (1.0 + math.cos(math.pi * progress))


def adapt_rig_pose(
    model,
    controls: torch.nn.Parameter,
    basis: torch.Tensor,
    optimizer: torch.optim.Optimizer,
    proxy: torch.Tensor,
    reference_joints: torch.Tensor,
    config: dict,
):
    """Adapt B-spline rig pose controls to the mesh-space proxy."""
    eps = float(config["sag_normal_eps"])
    sag_weight = float(config["sag_weight"])
    pose_reg_weight = float(config["pose_reg_weight"])
    target_normals = sequence_vertex_normals(proxy, model.faces, eps)

    sag_loss = proxy.new_zeros(())
    pose_reg = proxy.new_zeros(())
    for _ in range(int(config["rig_space_iters"])):
        optimizer.zero_grad(set_to_none=True)
        vertices, bones = model.deform(torch.einsum("tm,mjc->tjc", basis, controls))
        sag_loss = sag_weight * surface_aware_guidance_loss(
            vertices, proxy, model.faces, target_normals, eps
        )
        pose_reg = pose_reg_weight * pose_regularization_loss(
            bones, reference_joints, model.parents
        )
        (sag_loss + pose_reg).backward()
        optimizer.step()
    return sag_loss.detach(), pose_reg.detach()
