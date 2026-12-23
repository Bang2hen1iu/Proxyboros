# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# Copyright (c) 2026 Bangzhen Liu

from pathlib import Path

import numpy as np


def load_smplh_posedirs(model_path, vertex_count, joint_count, parents):
    model_path = Path(model_path)
    if not model_path.exists():
        raise FileNotFoundError(model_path)

    parents = np.asarray(parents, dtype=np.int64)
    roots = np.flatnonzero(parents < 0)
    if roots.shape != (1,) or int(roots[0]) != 0:
        raise ValueError("SMPL pose corrective expects exactly one root at index 0.")

    with np.load(model_path, allow_pickle=False) as data:
        if "posedirs" not in data:
            raise KeyError(f"{model_path} does not contain posedirs.")
        posedirs = np.asarray(data["posedirs"], dtype=np.float32)

    expected_pose_dim = (int(joint_count) - 1) * 9
    if posedirs.shape != (int(vertex_count), 3, expected_pose_dim):
        raise ValueError(
            "posedirs must have shape "
            f"({int(vertex_count)}, 3, {expected_pose_dim}); got {posedirs.shape}."
        )
    if not np.isfinite(posedirs).all():
        raise ValueError("posedirs contains non-finite values.")
    return np.ascontiguousarray(posedirs.reshape(int(vertex_count) * 3, expected_pose_dim).T)


def global_to_local_numpy(global_transforms, parents):
    transforms = np.asarray(global_transforms)
    parents = np.asarray(parents, dtype=np.int64)
    single_frame = transforms.ndim == 3
    if single_frame:
        transforms = transforms[None]
    if transforms.ndim != 4 or transforms.shape[1:] != (parents.shape[0], 4, 4):
        raise ValueError("global_transforms must have shape [J,4,4] or [T,J,4,4].")

    local = np.empty_like(transforms)
    for joint_idx, parent in enumerate(parents.tolist()):
        if parent < 0:
            local[:, joint_idx] = transforms[:, joint_idx]
        else:
            local[:, joint_idx] = (
                np.linalg.inv(transforms[:, int(parent)]) @ transforms[:, joint_idx]
            )
    return local[0] if single_frame else local


def relative_pose_rotations_from_global(rest_global, frame_global, parents):
    rest_local = global_to_local_numpy(rest_global, parents)
    frame_local = global_to_local_numpy(frame_global, parents)
    rest_rot = rest_local[..., :3, :3]
    frame_rot = frame_local[..., :3, :3]
    return frame_rot @ np.swapaxes(rest_rot, -1, -2)


def pose_corrective_offsets_numpy(relative_pose_rotations, basis, vertex_count):
    rotations = np.asarray(relative_pose_rotations, dtype=np.float32)
    basis = np.asarray(basis, dtype=np.float32)
    single_frame = rotations.ndim == 3
    if single_frame:
        rotations = rotations[None]
    if rotations.ndim != 4 or rotations.shape[-2:] != (3, 3):
        raise ValueError("relative_pose_rotations must have shape [J,3,3] or [T,J,3,3].")

    expected_pose_dim = (rotations.shape[1] - 1) * 9
    if basis.shape != (expected_pose_dim, int(vertex_count) * 3):
        raise ValueError(
            "pose corrective basis must have shape "
            f"({expected_pose_dim}, {int(vertex_count) * 3}); got {basis.shape}."
        )
    eye = np.eye(3, dtype=np.float32)
    pose_feature = (rotations[:, 1:] - eye).reshape(rotations.shape[0], -1)
    offsets = pose_feature @ basis
    offsets = offsets.reshape(rotations.shape[0], int(vertex_count), 3)
    return offsets[0] if single_frame else offsets
