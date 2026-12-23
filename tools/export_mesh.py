# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# Copyright (c) 2026 Bangzhen Liu

"""Blender exporter for 3-way comparison (initial/best/final) or standalone repaired GLB."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
from typing import Optional

import bpy
import numpy as np
from mathutils import Matrix, Vector

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.core.correctives import (
    load_smplh_posedirs,
    pose_corrective_offsets_numpy,
    relative_pose_rotations_from_global,
)


def topological_order(parents) -> list[int]:
    parent_values = [int(p) for p in np.asarray(parents, dtype=np.int64).tolist()]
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


def clear_scene() -> None:
    if bpy.context.object and bpy.context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete()
    for collection in (bpy.data.meshes, bpy.data.armatures, bpy.data.actions, bpy.data.materials):
        for block in list(collection):
            collection.remove(block)


def as_matrix(array) -> Matrix:
    return Matrix(np.asarray(array, dtype=np.float32).tolist())


def rigid_matrix(matrix: Matrix) -> Matrix:
    quat = matrix.to_quaternion()
    quat.normalize()
    return Matrix.LocRotScale(matrix.to_translation(), quat, Vector((1.0, 1.0, 1.0)))


def gltf_export_kwargs(
    output_path: str, *, nla_tracks: bool = False, export_yup: Optional[bool] = None
) -> dict:
    export_kwargs = {
        "filepath": output_path,
        "export_format": "GLB",
        "use_selection": True,
        "export_animations": True,
        "export_apply": False,
    }
    exporter_props = bpy.ops.export_scene.gltf.get_rna_type().properties
    prop_ids = {prop.identifier for prop in exporter_props}
    if nla_tracks and "export_animation_mode" in prop_ids:
        enum_ids = {item.identifier for item in exporter_props["export_animation_mode"].enum_items}
        if "NLA_TRACKS" in enum_ids:
            export_kwargs["export_animation_mode"] = "NLA_TRACKS"
    if nla_tracks and "export_nla_strips" in prop_ids:
        export_kwargs["export_nla_strips"] = True
    if "export_force_sampling" in prop_ids:
        export_kwargs["export_force_sampling"] = False
    if "export_materials" in prop_ids:
        enum_ids = {
            item.identifier
            for item in getattr(exporter_props["export_materials"], "enum_items", [])
        }
        export_kwargs["export_materials"] = "EXPORT" if "EXPORT" in enum_ids else True
    if export_yup is not None and "export_yup" in prop_ids:
        export_kwargs["export_yup"] = bool(export_yup)
    return export_kwargs


def export_glb(
    output_path: str, *, nla_tracks: bool = False, export_yup: Optional[bool] = None
) -> None:
    out_dir = os.path.dirname(output_path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.export_scene.gltf(
        **gltf_export_kwargs(output_path, nla_tracks=nla_tracks, export_yup=export_yup)
    )


def make_armature(tpose_data, object_name):
    bone_names = [str(name) for name in tpose_data["bone_names"].tolist()]
    parents = tpose_data["parents"].astype(np.int64)
    bone_heads = tpose_data["bone_heads"].astype(np.float32)
    bone_tails = tpose_data["bone_tails"].astype(np.float32)
    rest_transforms = None
    if "bone_global_transforms" in tpose_data:
        rest_transforms = tpose_data["bone_global_transforms"].astype(np.float32)

    arm_data = bpy.data.armatures.new(f"{object_name}_armature_data")
    arm_obj = bpy.data.objects.new(f"{object_name}_armature", arm_data)
    bpy.context.collection.objects.link(arm_obj)
    bpy.context.view_layer.objects.active = arm_obj
    arm_obj.select_set(True)

    bpy.ops.object.mode_set(mode="EDIT")
    edit_bones = {}
    for bone_idx, bone_name in enumerate(bone_names):
        bone = arm_data.edit_bones.new(bone_name)
        head = Vector(bone_heads[bone_idx])
        tail = Vector(bone_tails[bone_idx])
        if (tail - head).length < 1e-6:
            tail = head + Vector((0.0, 0.01, 0.0))
        bone.head = head
        bone.tail = tail
        edit_bones[bone_name] = bone

    if rest_transforms is not None:
        for bone_idx, bone_name in enumerate(bone_names):
            bone = edit_bones[bone_name]
            z_axis = as_matrix(rest_transforms[bone_idx]).to_3x3() @ Vector((0.0, 0.0, 1.0))
            if z_axis.length > 1e-6:
                bone.align_roll(z_axis.normalized())

    for bone_idx, parent_idx in enumerate(parents.tolist()):
        if parent_idx >= 0:
            bone = edit_bones[bone_names[bone_idx]]
            bone.parent = edit_bones[bone_names[parent_idx]]
            bone.use_connect = False

    bpy.ops.object.mode_set(mode="OBJECT")
    return arm_obj, bone_names


def make_mesh(tpose_data, bone_names, arm_obj, object_name):
    vertices = tpose_data["mesh_vertices"]
    faces = tpose_data["mesh_faces"]
    weights = tpose_data["skinning_weights"].astype(np.float32)

    mesh = bpy.data.meshes.new(f"{object_name}_mesh_data")
    mesh.from_pydata(vertices.tolist(), [], faces.tolist())
    mesh.update()
    mesh_obj = bpy.data.objects.new(f"{object_name}_mesh", mesh)
    bpy.context.collection.objects.link(mesh_obj)

    groups = [mesh_obj.vertex_groups.new(name=name) for name in bone_names]
    for vertex_idx in range(weights.shape[0]):
        for bone_idx, weight in enumerate(weights[vertex_idx]):
            if weight > 0.0:
                groups[bone_idx].add([vertex_idx], float(weight), "ADD")

    modifier = mesh_obj.modifiers.new("Armature", "ARMATURE")
    modifier.object = arm_obj
    if hasattr(modifier, "use_deform_preserve_volume"):
        modifier.use_deform_preserve_volume = False
    mesh_obj.parent = arm_obj
    return mesh_obj


def restored_global_matrices(sequence_data, frame_idx, restore_root_motion):
    matrices = sequence_data["bone_global_transforms"][frame_idx].astype(np.float32)
    if (
        not restore_root_motion
        or "root_transform" not in sequence_data
        or "aligned_root_transform" not in sequence_data
    ):
        return matrices

    root_transform = rigid_matrix(as_matrix(sequence_data["root_transform"][frame_idx]))
    aligned_root_transform = rigid_matrix(
        as_matrix(sequence_data["aligned_root_transform"][frame_idx])
    )
    restore_delta = root_transform @ aligned_root_transform.inverted()
    return np.stack(
        [np.array(restore_delta @ as_matrix(matrix), dtype=np.float32) for matrix in matrices],
        axis=0,
    )


def rest_to_pose_matrices(frame_matrices, rest_matrices):
    return np.stack(
        [
            np.array(
                as_matrix(frame_matrices[bone_idx]) @ as_matrix(rest_matrices[bone_idx]).inverted(),
                dtype=np.float32,
            )
            for bone_idx in range(frame_matrices.shape[0])
        ],
        axis=0,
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


def apply_animation(
    arm_obj, bone_names, tpose_data, sequence_data, action_name, fps, restore_root_motion
):
    frame_count = int(sequence_data["bone_global_transforms"].shape[0])
    bone_order = topological_order(tpose_data["parents"])
    rest_matrices = tpose_data["bone_global_transforms"].astype(np.float32)
    action = bpy.data.actions.new(action_name)
    arm_obj.animation_data_create()
    arm_obj.animation_data.action = action

    bpy.context.view_layer.objects.active = arm_obj
    arm_obj.select_set(True)
    bpy.ops.object.mode_set(mode="POSE")
    for bone_name in bone_names:
        arm_obj.pose.bones[bone_name].rotation_mode = "QUATERNION"

    scene = bpy.context.scene
    scene.frame_start = 1
    scene.frame_end = frame_count
    scene.render.fps = fps

    for frame_idx in range(frame_count):
        scene_frame = frame_idx + 1
        scene.frame_set(scene_frame)
        frame_matrices = restored_global_matrices(sequence_data, frame_idx, restore_root_motion)
        pose_matrices = rest_to_pose_matrices(frame_matrices, rest_matrices)
        for bone_idx in bone_order:
            bone_name = bone_names[bone_idx]
            pose_bone = arm_obj.pose.bones[bone_name]
            pose_bone.matrix = as_matrix(pose_matrices[bone_idx]) @ pose_bone.bone.matrix_local
            bpy.context.view_layer.update()
            pose_bone.keyframe_insert(data_path="location", frame=scene_frame)
            pose_bone.keyframe_insert(data_path="rotation_quaternion", frame=scene_frame)
            pose_bone.keyframe_insert(data_path="scale", frame=scene_frame)
        bpy.context.view_layer.update()

    bpy.ops.object.mode_set(mode="OBJECT")
    for fcurve in iter_action_fcurves(action):
        for key in fcurve.keyframe_points:
            key.interpolation = "CONSTANT"
    return action


def add_smplh_pose_corrective_animation(
    mesh_obj, tpose_data, sequence_data, pose_correction_path, action_name
):
    rest_vertices = tpose_data["mesh_vertices"]
    parents = tpose_data["parents"].astype(np.int64)
    rest_global = tpose_data["bone_global_transforms"].astype(np.float32)
    frame_global = sequence_data["bone_global_transforms"].astype(np.float32)
    basis = load_smplh_posedirs(
        pose_correction_path,
        vertex_count=int(rest_vertices.shape[0]),
        joint_count=int(parents.shape[0]),
        parents=parents,
    )
    relative_rotations = relative_pose_rotations_from_global(rest_global, frame_global, parents)
    offsets = pose_corrective_offsets_numpy(relative_rotations, basis, int(rest_vertices.shape[0]))

    if mesh_obj.data.shape_keys is None:
        mesh_obj.shape_key_add(name="Basis", from_mix=False)
    keys = []
    for frame_idx in range(offsets.shape[0]):
        key = mesh_obj.shape_key_add(name=f"pose_corrective_{frame_idx:04d}", from_mix=False)
        key.data.foreach_set(
            "co", (rest_vertices + offsets[frame_idx]).astype(np.float32).reshape(-1)
        )
        keys.append(key)

    shape_keys = mesh_obj.data.shape_keys
    shape_keys.animation_data_create()
    action = bpy.data.actions.new(action_name)
    shape_keys.animation_data.action = action

    scene = bpy.context.scene
    for frame_idx in range(offsets.shape[0]):
        scene_frame = frame_idx + 1
        scene.frame_set(scene_frame)
        for key_idx, key in enumerate(keys):
            key.value = 1.0 if key_idx == frame_idx else 0.0
            key.keyframe_insert(data_path="value", frame=scene_frame)
    for fcurve in iter_action_fcurves(action):
        for keyframe in fcurve.keyframe_points:
            keyframe.interpolation = "CONSTANT"
    print(f"Added {len(keys)} pose corrective shape keys to {mesh_obj.name}.", flush=True)
    return action


COMPARE_ENTRIES = (
    ("initial", (0.65, 0.65, 0.65, 1.0)),
    ("best", (0.20, 0.45, 0.95, 1.0)),
    ("final", (0.20, 0.75, 0.35, 1.0)),
)


def assign_material(mesh_obj, name, color):
    material = bpy.data.materials.new(name)
    material.diffuse_color = color
    if material.node_tree is None:
        material.use_nodes = True
    principled = next(
        (node for node in material.node_tree.nodes if node.type == "BSDF_PRINCIPLED"),
        None,
    )
    if principled is not None:
        base_color = principled.inputs.get("Base Color")
        alpha = principled.inputs.get("Alpha")
        if base_color is not None:
            base_color.default_value = color
        if alpha is not None:
            alpha.default_value = color[3]
    mesh_obj.data.materials.append(material)
    for polygon in mesh_obj.data.polygons:
        polygon.material_index = len(mesh_obj.data.materials) - 1


def make_label(text, location, size):
    font_curve = bpy.data.curves.new(f"{text}_label_data", "FONT")
    font_curve.body = text
    font_curve.align_x = "CENTER"
    font_curve.size = size
    label_obj = bpy.data.objects.new(f"{text}_label", font_curve)
    label_obj.location = location
    bpy.context.collection.objects.link(label_obj)
    bpy.ops.object.select_all(action="DESELECT")
    label_obj.select_set(True)
    bpy.context.view_layer.objects.active = label_obj
    bpy.ops.object.convert(target="MESH")
    return bpy.context.object


def add_action_to_shared_track(animated_data, track_name):
    if animated_data.animation_data is None or animated_data.animation_data.action is None:
        raise ValueError(f"{animated_data.name} has no action to export.")
    action = animated_data.animation_data.action
    track = animated_data.animation_data.nla_tracks.new()
    track.name = track_name
    strip = track.strips.new(track_name, int(action.frame_range[0]), action)
    strip.name = track_name
    animated_data.animation_data.action = None


def _load_sequence(npz_path: Path) -> dict[str, np.ndarray]:
    with np.load(npz_path, allow_pickle=False) as data:
        keys = ("bone_global_transforms", "root_transform", "aligned_root_transform")
        return {k: data[k] for k in keys if k in data.files}


def _has_model_path(model_path: str) -> bool:
    text = (model_path or "").strip()
    return bool(text) and text.lower() not in ("none", "null")


def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exp-dir", required=True, help="Repair output folder containing initial/best/final.")
    parser.add_argument("--output", required=True, help="Output GLB file path.")
    parser.add_argument("--fps", type=int, default=16)
    parser.add_argument("--pose-correction-path", default="", help="Optional SMPL/SMPL-H NPZ for pose correctives.")
    parser.add_argument("--export-yup", type=int, default=0)
    parser.add_argument("--mode", choices=("compare", "repaired"), default="compare")
    parser.add_argument(
        "--checkpoint",
        default="best",
        help="Checkpoint folder to export in 'repaired' mode (default: best).",
    )
    return parser.parse_args(argv)


def main():
    args = parse_args()
    root = Path(args.exp_dir)
    output_path = Path(args.output)
    name = output_path.stem
    use_correctives = _has_model_path(args.pose_correction_path)

    clear_scene()
    tpose_dir = root / ("initial" if args.mode == "compare" else args.checkpoint)
    with np.load(tpose_dir / "skeleton_tpose.npz", allow_pickle=False) as data:
        rig = dict(data)

    if args.mode == "repaired":
        sequence = _load_sequence(root / args.checkpoint / "skeleton_sequence.npz")
        arm, names = make_armature(rig, name)
        mesh = make_mesh(rig, names, arm, name)
        bpy.ops.object.select_all(action="DESELECT")
        if use_correctives:
            add_smplh_pose_corrective_animation(
                mesh, rig, sequence, args.pose_correction_path, f"{name}_pose_corrective"
            )
        apply_animation(arm, names, rig, sequence, name, int(args.fps), True)
        if use_correctives:
            add_action_to_shared_track(arm, f"{name}_sync")
            add_action_to_shared_track(mesh.data.shape_keys, f"{name}_sync")
        export_glb(
            str(output_path.resolve()),
            nla_tracks=use_correctives,
            export_yup=bool(int(args.export_yup)),
        )
        return

    lower = rig["mesh_vertices"].min(axis=0)
    upper = rig["mesh_vertices"].max(axis=0)
    size = float((upper - lower).max())
    spacing = max(1.08 * (upper[0] - lower[0]), size * 0.05)

    for i, (label, color) in enumerate(COMPARE_ENTRIES):
        sequence = _load_sequence(root / label / "skeleton_sequence.npz")
        obj_name = f"{name}_{label}"
        arm, names = make_armature(rig, obj_name)
        mesh = make_mesh(rig, names, arm, obj_name)
        assign_material(mesh, f"{obj_name}_material", color)
        x = (i - 1) * spacing
        arm.location.x += x - (lower[0] + upper[0]) / 2.0
        make_label(label, (x, lower[1] - 0.065 * size, upper[2] + 0.035 * size), size * 0.06)
        bpy.ops.object.select_all(action="DESELECT")
        if use_correctives:
            add_smplh_pose_corrective_animation(
                mesh, rig, sequence, args.pose_correction_path, f"{obj_name}_pose_corrective"
            )
        apply_animation(arm, names, rig, sequence, obj_name, int(args.fps), True)
        add_action_to_shared_track(arm, f"{name}_sync")
        if use_correctives:
            add_action_to_shared_track(mesh.data.shape_keys, f"{name}_sync")

    export_glb(str(output_path.resolve()), nla_tracks=True, export_yup=bool(int(args.export_yup)))


if __name__ == "__main__":
    main()
