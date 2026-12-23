# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# Copyright (c) 2026 Bangzhen Liu

"""Load rigged animation sequences and write Proxyboros sequence checkpoints."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import potpourri3d as pp3d
import torch

from .correctives import load_smplh_posedirs
from .pose import SequencePoseModel


RIG_FIELDS = (
    "mesh_vertices",
    "mesh_faces",
    "skinning_weights",
    "parents",
    "bone_global_transforms",
    "bone_names",
    "bone_heads",
    "bone_tails",
)
ROOT_FIELDS = (
    "root_translation",
    "root_rotation_quat",
    "root_transform",
    "aligned_root_transform",
)


def quad_to_tri(faces: np.ndarray) -> np.ndarray:
    """Split quad faces [F, 4] into triangle faces [2F, 3]."""
    return np.concatenate([faces[:, [0, 1, 2]], faces[:, [0, 2, 3]]], axis=0)


def load_npz(path: str | Path, fields: tuple[str, ...] | None = None) -> dict[str, np.ndarray]:
    with np.load(path, allow_pickle=False) as data:
        keys = data.files if fields is None else [k for k in fields if k in data.files]
        return {key: data[key] for key in keys}


def _resolve_model_path(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in ("none", "null"):
        return None
    return text


def load_sequence_pose_data(config: dict, device: str | torch.device):
    anim_dir = Path(config["anim_dir"])
    tpose = load_npz(anim_dir / "skeleton_tpose.npz", RIG_FIELDS)
    sequence = load_npz(
        anim_dir / "skeleton_sequence.npz", ("bone_global_transforms", *ROOT_FIELDS)
    )

    pose_bone_global = sequence["bone_global_transforms"]
    frame_start = int(config.get("frame_start", 0))
    frame_count = int(config.get("frame_count", pose_bone_global.shape[0] - frame_start))
    if frame_count <= 0:
        raise ValueError("frame_count must be positive.")
    if frame_start < 0 or frame_start + frame_count > pose_bone_global.shape[0]:
        raise ValueError(f"frame range must stay in [0, {pose_bone_global.shape[0] - 1}].")
    frame_slice = slice(frame_start, frame_start + frame_count)

    faces_np = np.asarray(tpose["mesh_faces"], dtype=np.int64)
    if faces_np.ndim != 2 or faces_np.shape[1] not in (3, 4):
        raise ValueError(f"Expected triangle or quad faces, got shape {faces_np.shape}.")
    if faces_np.shape[1] == 4:
        faces_np = quad_to_tri(faces_np)

    pose_correction_path = _resolve_model_path(config.get("pose_correction_path"))
    basis = None
    if pose_correction_path is not None:
        basis = torch.as_tensor(
            load_smplh_posedirs(
                pose_correction_path,
                vertex_count=len(tpose["mesh_vertices"]),
                joint_count=len(tpose["parents"]),
                parents=tpose["parents"],
            ),
            dtype=torch.float32,
            device=device,
        )

    model = SequencePoseModel(
        rest_vertices=torch.tensor(tpose["mesh_vertices"], dtype=torch.float32, device=device),
        faces=torch.tensor(faces_np, dtype=torch.long, device=device),
        skinning_weights=torch.tensor(
            tpose["skinning_weights"], dtype=torch.float32, device=device
        ),
        parents=torch.tensor(tpose["parents"], dtype=torch.long, device=device),
        rest_bone_global=torch.tensor(
            tpose["bone_global_transforms"], dtype=torch.float32, device=device
        ),
        pose_bone_global=torch.tensor(
            pose_bone_global[frame_slice],
            dtype=torch.float32,
            device=device,
        ),
        pose_corrective_basis=basis,
        freeze_root_bone=bool(config.get("freeze_root_bone", True)),
    )
    data = {
        "rest_vertices": model.rest_vertices,
        "faces": model.faces,
        "skinning_weights": model.skinning_weights,
        "parents": model.parents,
        "bone_names": [str(name) for name in tpose["bone_names"].tolist()],
        "bone_heads": torch.tensor(tpose["bone_heads"], dtype=torch.float32, device=device),
        "bone_tails": torch.tensor(tpose["bone_tails"], dtype=torch.float32, device=device),
        "rest_bone_global": model.rest_bone_global,
    }
    for key in ROOT_FIELDS:
        if key in sequence:
            data[key] = torch.tensor(
                sequence[key][frame_slice],
                dtype=torch.float32,
                device=device,
            )
    return model, data


def write_obj(path: str | Path, vertices: torch.Tensor, faces: torch.Tensor) -> None:
    pp3d.write_mesh(
        vertices.detach().cpu().numpy(),
        faces.detach().cpu().numpy(),
        str(path),
    )


def write_obj_sequence(
    out_dir: str | Path,
    expname: str,
    tag: str,
    vertices: torch.Tensor,
    faces: torch.Tensor,
) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    faces_np = tensor_to_numpy(faces)
    for frame, points in enumerate(tensor_to_numpy(vertices)):
        pp3d.write_mesh(points, faces_np, str(out_dir / f"{expname}_{tag}_{frame:04d}.obj"))


def tensor_to_numpy(value):
    if isinstance(value, torch.Tensor):
        return value.detach().cpu().numpy()
    return value


def save_sequence_checkpoint(
    out_dir: str | Path,
    data: dict,
    vertices: torch.Tensor,
    bone_global: torch.Tensor,
) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_obj(out_dir / "obj_tpose.obj", data["rest_vertices"], data["faces"])
    np.savez_compressed(
        out_dir / "skeleton_tpose.npz",
        bone_heads=tensor_to_numpy(data["bone_heads"]),
        bone_tails=tensor_to_numpy(data["bone_tails"]),
        parents=tensor_to_numpy(data["parents"]),
        bone_names=np.array(data["bone_names"]),
        skinning_weights=tensor_to_numpy(data["skinning_weights"]),
        bone_global_transforms=tensor_to_numpy(data["rest_bone_global"]),
        mesh_vertices=tensor_to_numpy(data["rest_vertices"]),
        mesh_faces=tensor_to_numpy(data["faces"]),
    )
    sequence_payload = {
        "bone_global_transforms": tensor_to_numpy(bone_global),
        "mesh_vertices_sequence": tensor_to_numpy(vertices),
        "parents": tensor_to_numpy(data["parents"]),
        "bone_names": np.array(data["bone_names"]),
        "skinning_weights": tensor_to_numpy(data["skinning_weights"]),
    }
    for key in ROOT_FIELDS:
        if key in data:
            sequence_payload[key] = tensor_to_numpy(data[key])
    np.savez_compressed(out_dir / "skeleton_sequence.npz", **sequence_payload)
