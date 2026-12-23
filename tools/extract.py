# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# Copyright (c) 2026 Bangzhen Liu

"""Extract rigged mesh and skeletal animation from GLB/GLTF/FBX into Proxyboros NPZ format."""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

import bpy
import numpy as np
from mathutils import Matrix, Vector

WORLD_UP = Vector((0.0, 0.0, 1.0))
SUPPORTED_SUFFIXES = (".glb", ".gltf", ".fbx")


def clear_scene() -> None:
    if bpy.context.object and bpy.context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete()
    for collection in (bpy.data.meshes, bpy.data.armatures, bpy.data.actions, bpy.data.materials):
        for block in list(collection):
            collection.remove(block)


def export_obj(filepath: str, meshes) -> None:
    bpy.ops.object.select_all(action="DESELECT")
    for obj in meshes:
        obj.select_set(True)
    if hasattr(bpy.ops.wm, "obj_export"):
        bpy.ops.wm.obj_export(
            filepath=filepath,
            export_selected_objects=True,
            export_materials=False,
            export_triangulated_mesh=True,
        )
    else:
        bpy.ops.export_scene.obj(
            filepath=filepath,
            use_selection=True,
            use_materials=False,
            use_triangles=True,
        )


def iter_action_fcurves(action):
    legacy_fcurves = getattr(action, "fcurves", None)
    if legacy_fcurves is not None:
        yield from legacy_fcurves
        return
    for layer in getattr(action, "layers", []):
        for strip in getattr(layer, "strips", []):
            for channelbag in getattr(strip, "channelbags", []):
                yield from channelbag.fcurves


def get_armature_and_meshes():
    armature = None
    meshes = []
    for obj in bpy.context.scene.objects:
        if obj.type == "ARMATURE" and armature is None:
            armature = obj
        elif obj.type == "MESH":
            meshes.append(obj)
    return armature, sorted(meshes, key=lambda obj: obj.name)


def filter_skinned_meshes(meshes, bone_to_idx):
    skinned = []
    for mesh_obj in meshes:
        vgroups = mesh_obj.vertex_groups
        has_skinning = False
        for vert in mesh_obj.data.vertices:
            for group in vert.groups:
                if vgroups[group.group].name in bone_to_idx and group.weight > 0.0:
                    has_skinning = True
                    break
            if has_skinning:
                break
        if has_skinning:
            skinned.append(mesh_obj)
    if not skinned:
        print("Warning: no skinned meshes found; falling back to all mesh objects.", flush=True)
        return meshes
    if len(skinned) != len(meshes):
        skipped = [m.name for m in meshes if m not in skinned]
        print(f"Skipping unskinned/helper meshes: {skipped}", flush=True)
    return skinned


def extract_skeleton_topology(armature):
    bone_names = [bone.name for bone in armature.pose.bones]
    bone_to_idx = {name: idx for idx, name in enumerate(bone_names)}
    parents = np.full(len(bone_names), -1, dtype=np.int64)
    for bone in armature.pose.bones:
        if bone.parent is not None:
            parents[bone_to_idx[bone.name]] = bone_to_idx[bone.parent.name]
    return bone_names, bone_to_idx, parents


def extract_pose_bone_positions(armature, bone_names):
    heads, tails, transforms = [], [], []
    for bone_name in bone_names:
        bone = armature.pose.bones[bone_name]
        world_matrix = armature.matrix_world @ bone.matrix
        heads.append(np.array(world_matrix @ Vector((0.0, 0.0, 0.0)), dtype=np.float32))
        tails.append(np.array(world_matrix @ Vector((0.0, bone.length, 0.0)), dtype=np.float32))
        transforms.append(np.array(world_matrix, dtype=np.float32))
    return (
        np.stack(heads, axis=0),
        np.stack(tails, axis=0),
        np.stack(transforms, axis=0),
    )


def extract_skinning_weights(meshes, bone_to_idx):
    n_bones = len(bone_to_idx)
    all_weights = []
    mesh_names = []
    vertex_offsets = [0]
    for mesh_obj in meshes:
        mesh = mesh_obj.data
        weights = np.zeros((len(mesh.vertices), n_bones), dtype=np.float32)
        vgroups = mesh_obj.vertex_groups
        for vert in mesh.vertices:
            for group in vert.groups:
                bone_idx = bone_to_idx.get(vgroups[group.group].name)
                if bone_idx is not None:
                    weights[vert.index, bone_idx] = group.weight
        all_weights.append(weights)
        mesh_names.append(mesh_obj.name)
        vertex_offsets.append(vertex_offsets[-1] + len(mesh.vertices))
    if not all_weights:
        return (
            np.zeros((0, n_bones), dtype=np.float32),
            mesh_names,
            np.array(vertex_offsets, dtype=np.int64),
        )
    return np.concatenate(all_weights, axis=0), mesh_names, np.array(vertex_offsets, dtype=np.int64)


def extract_mesh_geometry(meshes, use_evaluated=False):
    all_vertices = []
    all_faces = []
    vertex_offset = 0
    depsgraph = bpy.context.evaluated_depsgraph_get() if use_evaluated else None
    for mesh_obj in meshes:
        eval_obj = mesh_obj.evaluated_get(depsgraph) if use_evaluated else mesh_obj
        mesh = eval_obj.to_mesh() if use_evaluated else mesh_obj.data
        try:
            matrix_world = mesh_obj.matrix_world
            all_vertices.extend(
                np.array(matrix_world @ vert.co, dtype=np.float32) for vert in mesh.vertices
            )
            for poly in mesh.polygons:
                face = [vertex_offset + int(idx) for idx in poly.vertices]
                if len(face) == 3:
                    all_faces.append(face)
                elif len(face) > 3:
                    for i in range(1, len(face) - 1):
                        all_faces.append([face[0], face[i], face[i + 1]])
            vertex_offset += len(mesh.vertices)
        finally:
            if use_evaluated:
                eval_obj.to_mesh_clear()
    if not all_vertices or not all_faces:
        raise ValueError("No mesh geometry found while extracting rig data.")
    return np.asarray(all_vertices, dtype=np.float32), np.asarray(all_faces, dtype=np.int64)


def capture_root_transform(armature, root_bone):
    root_matrix = armature.matrix_world @ root_bone.matrix
    quat = root_matrix.to_quaternion()
    quat.normalize()
    rigid_root = Matrix.LocRotScale(root_matrix.to_translation(), quat, Vector((1.0, 1.0, 1.0)))
    return {
        "translation": np.array(root_matrix.to_translation(), dtype=np.float32),
        "rotation_quat": np.array([quat.w, quat.x, quat.y, quat.z], dtype=np.float32),
        "rotation_matrix": np.array(quat.to_matrix(), dtype=np.float32),
        "transform": np.array(rigid_root, dtype=np.float32),
    }


def align_and_cancel_root_motion(armature, root_bone):
    bpy.context.view_layer.update()
    ws_matrix = armature.matrix_world @ root_bone.matrix
    new_ws_matrix = ws_matrix.copy()
    new_ws_matrix.translation = Vector((0.0, 0.0, 0.0))
    root_bone.matrix = armature.matrix_world.inverted() @ new_ws_matrix
    bpy.context.view_layer.update()

    if not root_bone.children:
        current_up_ws = (armature.matrix_world @ root_bone.matrix).to_quaternion() @ Vector(
            (0.0, 1.0, 0.0)
        )
    else:
        child = root_bone.children[0]
        root_pos = (armature.matrix_world @ root_bone.matrix).to_translation()
        child_pos = (armature.matrix_world @ child.matrix).to_translation()
        current_up_ws = (child_pos - root_pos).normalized()

    if current_up_ws.length > 0.001:
        rot_diff = current_up_ws.rotation_difference(WORLD_UP)
        current_rot = (armature.matrix_world @ root_bone.matrix).to_quaternion()
        new_rot = rot_diff @ current_rot
        final_ws = Matrix.LocRotScale(Vector((0.0, 0.0, 0.0)), new_rot, Vector((1.0, 1.0, 1.0)))
        root_bone.matrix = armature.matrix_world.inverted() @ final_ws
    bpy.context.view_layer.update()


def sample_action_frames(action, max_frames: int):
    f_start = int(round(action.frame_range[0]))
    f_end = int(round(action.frame_range[1]))
    total_frames = max(f_end - f_start + 1, 1)
    if max_frames <= 0 or total_frames <= max_frames:
        return list(range(f_start, f_end + 1)), total_frames, False
    step = (total_frames - 1) / (max_frames - 1)
    return [round(f_start + i * step) for i in range(max_frames)], total_frames, True


def _clear_nla_tracks(armature):
    if not armature.animation_data:
        return
    for track in list(armature.animation_data.nla_tracks):
        armature.animation_data.nla_tracks.remove(track)


def _select_actions(armature, suffix: str, requested_action: str | None):
    if requested_action:
        action = bpy.data.actions.get(requested_action)
        if action is None:
            raise ValueError(
                f"Action '{requested_action}' not found. Available: {[a.name for a in bpy.data.actions]}"
            )
        return [action]

    if suffix == ".fbx":
        if armature.animation_data and armature.animation_data.action is not None:
            return [armature.animation_data.action]
        pose_actions = [
            action
            for action in bpy.data.actions
            if any(fc.data_path.startswith("pose.bones") for fc in iter_action_fcurves(action))
        ]
        if pose_actions:
            return [pose_actions[0]]
        return [bpy.data.actions[0]] if bpy.data.actions else []

    return list(bpy.data.actions)


def _sanitize_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_") or "clip"


def _export_clip(
    out_dir: Path,
    armature,
    root_bone,
    meshes,
    bone_names,
    parents,
    skinning_weights,
    mesh_names,
    vertex_offsets,
    action,
    max_frames: int,
    align_root: bool,
    export_frame_objs: bool,
):
    out_dir.mkdir(parents=True, exist_ok=True)
    bpy.context.view_layer.objects.active = armature

    # 1. Extract rest T-pose
    bpy.ops.object.mode_set(mode="POSE")
    if armature.animation_data:
        armature.animation_data.action = None
    bpy.ops.pose.select_all(action="SELECT")
    bpy.ops.pose.transforms_clear()
    bpy.context.view_layer.update()

    tpose_root_before = capture_root_transform(armature, root_bone)
    if align_root:
        align_and_cancel_root_motion(armature, root_bone)
    tpose_root_after = capture_root_transform(armature, root_bone)
    bpy.ops.object.mode_set(mode="OBJECT")

    mesh_vertices, mesh_faces = extract_mesh_geometry(meshes, use_evaluated=True)
    if mesh_vertices.shape[0] != skinning_weights.shape[0]:
        mesh_vertices, mesh_faces = extract_mesh_geometry(meshes, use_evaluated=False)

    tpose_heads, tpose_tails, tpose_transforms = extract_pose_bone_positions(armature, bone_names)
    export_obj(str(out_dir / "obj_tpose.obj"), meshes)
    np.savez_compressed(
        out_dir / "skeleton_tpose.npz",
        bone_heads=tpose_heads,
        bone_tails=tpose_tails,
        parents=parents,
        bone_names=np.array(bone_names),
        skinning_weights=skinning_weights,
        bone_global_transforms=tpose_transforms,
        mesh_vertices=mesh_vertices,
        mesh_faces=mesh_faces,
        root_translation=tpose_root_before["translation"],
        root_rotation_quat=tpose_root_before["rotation_quat"],
        root_rotation_matrix=tpose_root_before["rotation_matrix"],
        root_transform=tpose_root_before["transform"],
        aligned_root_translation=tpose_root_after["translation"],
        aligned_root_rotation_quat=tpose_root_after["rotation_quat"],
        aligned_root_rotation_matrix=tpose_root_after["rotation_matrix"],
        aligned_root_transform=tpose_root_after["transform"],
        mesh_names=np.array(mesh_names),
        vertex_offsets=vertex_offsets,
    )

    if action is None:
        print(f"No animation action found; exported T-pose only to {out_dir}", flush=True)
        return

    # 2. Extract animated sequence
    if armature.animation_data is None:
        armature.animation_data_create()
    armature.animation_data.action = action
    sample_frames, total_frames, sampled = sample_action_frames(action, max_frames)
    print(
        f"Extracting action '{action.name}': {len(sample_frames)}/{total_frames} frames "
        f"({'sampled' if sampled else 'all'}) -> {out_dir}",
        flush=True,
    )

    scene = bpy.context.scene
    records = []
    for sample_idx, frame_idx in enumerate(sample_frames):
        scene.frame_set(frame_idx)
        bpy.context.view_layer.update()
        root_before = capture_root_transform(armature, root_bone)
        if align_root:
            bpy.ops.object.mode_set(mode="POSE")
            align_and_cancel_root_motion(armature, root_bone)
            bpy.ops.object.mode_set(mode="OBJECT")
        root_after = capture_root_transform(armature, root_bone)
        heads, tails, transforms = extract_pose_bone_positions(armature, bone_names)
        if export_frame_objs:
            export_obj(str(out_dir / f"obj_{sample_idx:06d}.obj"), meshes)
        records.append(
            {
                "bone_heads": heads,
                "bone_tails": tails,
                "bone_global_transforms": transforms,
                "root_before": root_before,
                "root_after": root_after,
                "source_frame": int(frame_idx),
                "sample_index": int(sample_idx),
            }
        )

    np.savez_compressed(
        out_dir / "skeleton_sequence.npz",
        bone_heads=np.stack([r["bone_heads"] for r in records], axis=0),
        bone_tails=np.stack([r["bone_tails"] for r in records], axis=0),
        parents=parents,
        bone_names=np.array(bone_names),
        skinning_weights=skinning_weights,
        bone_global_transforms=np.stack([r["bone_global_transforms"] for r in records], axis=0),
        root_translation=np.stack([r["root_before"]["translation"] for r in records], axis=0),
        root_rotation_quat=np.stack([r["root_before"]["rotation_quat"] for r in records], axis=0),
        root_rotation_matrix=np.stack([r["root_before"]["rotation_matrix"] for r in records], axis=0),
        root_transform=np.stack([r["root_before"]["transform"] for r in records], axis=0),
        aligned_root_translation=np.stack([r["root_after"]["translation"] for r in records], axis=0),
        aligned_root_rotation_quat=np.stack([r["root_after"]["rotation_quat"] for r in records], axis=0),
        aligned_root_rotation_matrix=np.stack(
            [r["root_after"]["rotation_matrix"] for r in records], axis=0
        ),
        aligned_root_transform=np.stack([r["root_after"]["transform"] for r in records], axis=0),
        source_frames=np.array([r["source_frame"] for r in records], dtype=np.int64),
        sample_indices=np.array([r["sample_index"] for r in records], dtype=np.int64),
        mesh_names=np.array(mesh_names),
        vertex_offsets=vertex_offsets,
    )


def process_asset(
    asset_path: Path,
    output_dir: Path,
    max_frames: int,
    requested_action: str | None,
    align_root: bool,
    export_frame_objs: bool,
) -> None:
    clear_scene()
    suffix = asset_path.suffix.lower()
    if suffix in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=str(asset_path))
    elif suffix == ".fbx":
        bpy.ops.import_scene.fbx(filepath=str(asset_path))
    else:
        raise ValueError(f"Unsupported asset format: {asset_path}")

    armature, meshes = get_armature_and_meshes()
    if armature is None or not meshes:
        raise RuntimeError(f"No armature + mesh pair found in {asset_path}")
    root_bone = next((bone for bone in armature.pose.bones if bone.parent is None), None)
    if root_bone is None:
        raise RuntimeError(f"No root bone found in {asset_path}")

    bone_names, bone_to_idx, parents = extract_skeleton_topology(armature)
    meshes = filter_skinned_meshes(meshes, bone_to_idx)
    skinning_weights, mesh_names, vertex_offsets = extract_skinning_weights(meshes, bone_to_idx)
    _clear_nla_tracks(armature)

    actions = _select_actions(armature, suffix, requested_action)
    if not actions:
        _export_clip(
            output_dir / asset_path.stem / "animation",
            armature,
            root_bone,
            meshes,
            bone_names,
            parents,
            skinning_weights,
            mesh_names,
            vertex_offsets,
            None,
            max_frames,
            align_root,
            export_frame_objs,
        )
        return

    for action in actions:
        sample_dir = (
            asset_path.stem
            if len(actions) == 1
            else f"{asset_path.stem}_{_sanitize_name(action.name)}"
        )
        _export_clip(
            output_dir / sample_dir / "animation",
            armature,
            root_bone,
            meshes,
            bone_names,
            parents,
            skinning_weights,
            mesh_names,
            vertex_offsets,
            action,
            max_frames,
            align_root,
            export_frame_objs,
        )


def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        type=Path,
        required=True,
        help="Input .glb/.gltf/.fbx file or directory containing assets.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Output directory where <sample>/animation/ folders will be created.",
    )
    parser.add_argument(
        "--max-frames",
        type=int,
        default=1000,
        help="Maximum frames to sample per clip (<= 0 exports all frames).",
    )
    parser.add_argument("--action", help="Optional specific action name to extract.")
    parser.add_argument(
        "--no-align-root",
        action="store_true",
        help="Keep raw world-space root transforms instead of centering and aligning root up.",
    )
    parser.add_argument(
        "--export-frame-objs",
        action="store_true",
        help="Also export per-frame obj_XXXXXX.obj meshes alongside NPZ files.",
    )
    return parser.parse_args(argv)


def main() -> None:
    args = parse_args()
    input_path = args.input.expanduser().resolve()
    output_dir = args.output.expanduser().resolve()
    if input_path.is_file():
        assets = [input_path]
    elif input_path.is_dir():
        assets = sorted(
            p for p in input_path.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_SUFFIXES
        )
    else:
        raise FileNotFoundError(input_path)
    if not assets:
        raise ValueError(f"No .glb/.gltf/.fbx assets found at {input_path}")

    for asset in assets:
        process_asset(
            asset,
            output_dir,
            max_frames=args.max_frames,
            requested_action=args.action,
            align_root=not args.no_align_root,
            export_frame_objs=args.export_frame_objs,
        )
    print(f"Extraction finished for {len(assets)} asset(s).", flush=True)


if __name__ == "__main__":
    main()
