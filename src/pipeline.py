# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# Copyright (c) 2026 Bangzhen Liu

"""Progressive Mesh-Rig Optimization (PMRO) alternating mesh-space and rig-space stages."""

from __future__ import annotations

from pathlib import Path
import subprocess

import torch
import yaml

from .core.bspline import build_bspline_basis
from .core.collisions import batched_collision_pairs, valid_collision_mask
from .core.io import load_sequence_pose_data, save_sequence_checkpoint, write_obj_sequence
from .core.mesh_space import build_mesh_space_support, build_mesh_space_system, explore_mesh_proxy
from .profiling import StageProfiler
from .core.rig_space import adapt_rig_pose, rig_space_learning_rate, root_relative_joint_positions


def count_collisions(
    vertices: torch.Tensor,
    faces: torch.Tensor,
    search_tree,
    ignored_pair_ids: torch.Tensor | None = None,
) -> int:
    pairs = batched_collision_pairs(vertices, faces, search_tree)
    valid = valid_collision_mask(pairs, int(faces.shape[0]), ignored_pair_ids)
    return int(valid.sum())


def export_glb_animation(config: dict, mode: str = "compare") -> Path:
    """Invoke Blender subprocess to export a comparison or standalone repaired GLB."""
    savepath = Path(config["savepath"])
    if mode == "compare":
        output = savepath / "comparison" / f"{config['expname']}_compare_mesh.glb"
    elif mode == "repaired":
        output = savepath / "comparison" / f"{config['expname']}_repaired.glb"
    else:
        raise ValueError(f"Unsupported GLB export mode: {mode}")

    script = Path(__file__).resolve().parents[1] / "tools" / "export_mesh.py"
    pose_correction_path = config.get("pose_correction_path") or ""
    subprocess.run(
        [
            str(config.get("blender_binary", "blender")),
            "--background",
            "--python-exit-code",
            "1",
            "--python",
            str(script),
            "--",
            "--exp-dir",
            str(savepath),
            "--output",
            str(output),
            "--fps",
            str(int(config.get("compare_fps", 16))),
            "--pose-correction-path",
            str(pose_correction_path),
            "--export-yup",
            str(int(bool(config.get("glb_export_yup", False)))),
            "--mode",
            mode,
        ],
        check=True,
    )
    return output


def repair(config: dict) -> Path:
    if config["device"] != "cuda" or not torch.cuda.is_available():
        raise RuntimeError(
            "The BVH extension requires CUDA. Select a GPU with CUDA_VISIBLE_DEVICES."
        )
    from mesh_intersection.bvh_search_tree import BVH

    for key in ("num_iters", "mesh_space_iters", "rig_space_iters", "max_collisions"):
        if int(config[key]) <= 0:
            raise ValueError(f"{key} must be positive.")

    path = Path(config["savepath"])
    name = config["expname"]
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.yaml").write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

    profiler = StageProfiler(bool(config.get("profile_stages", False)), config["device"])
    model, data = load_sequence_pose_data(config, config["device"])
    search_tree = BVH(max_collisions=int(config["max_collisions"]))
    basis = build_bspline_basis(
        model.frames,
        int(config["bspline_interval"]),
        int(config["bspline_degree"]),
        device=model.faces.device,
    )
    controls = torch.nn.Parameter(basis.new_zeros(basis.shape[1], model.bones, 3))
    optimizer = torch.optim.Adam([controls], lr=float(config["rig_space_lr"]))

    with torch.no_grad():
        support = build_mesh_space_support(model.rest_vertices, model.faces, search_tree, config)
        vertices, bones = model.deform(torch.einsum("tm,mjc->tjc", basis, controls))
        reference_joints = root_relative_joint_positions(bones, model.parents)
        system = build_mesh_space_system(
            vertices,
            model.faces,
            float(config["laplacian_alpha"]),
            virtual_laplacian=support.virtual_laplacian,
        )
        best_count = count_collisions(vertices, model.faces, search_tree, support.ignored_pair_ids)
        best_vertices, best_bones, best_iter = vertices, bones, 0

    with profiler.measure("initial_io"):
        save_sequence_checkpoint(path / "initial", data, vertices, bones)
        write_obj_sequence(path / "initial", name, "initial", vertices, model.faces)

    delta = torch.einsum("tm,mjc->tjc", basis, controls).detach()
    proxy = vertices
    log_every = int(config.get("log_every", 5))
    save_every = int(config.get("save_every", 50))
    num_iters = int(config["num_iters"])

    for step in range(num_iters):
        iteration = step + 1
        log = iteration in (1, num_iters) or (log_every > 0 and iteration % log_every == 0)
        with profiler.measure("round_compute"):
            with profiler.measure("mesh_space_stage"):
                proxy, pen, curv = explore_mesh_proxy(
                    vertices,
                    system,
                    model.faces,
                    search_tree,
                    config,
                    ignored_pair_ids=support.ignored_pair_ids,
                    profiler=profiler,
                )
            if log:
                mesh_space_col = count_collisions(
                    proxy, model.faces, search_tree, support.ignored_pair_ids
                )
            with profiler.measure("rig_space_stage"):
                lr = rig_space_learning_rate(step, config)
                optimizer.param_groups[0]["lr"] = lr
                sag_loss, pose_reg = adapt_rig_pose(
                    model, controls, basis, optimizer, proxy, reference_joints, config
                )
                with torch.no_grad():
                    delta = torch.einsum("tm,mjc->tjc", basis, controls)
                    vertices, bones = model.deform(delta)
            rig_space_col = count_collisions(
                vertices, model.faces, search_tree, support.ignored_pair_ids
            )
            if rig_space_col < best_count:
                best_vertices, best_bones = vertices, bones
                best_count, best_iter = rig_space_col, iteration
            if log:
                print(
                    f"round {iteration:04d} "
                    f"mesh_tpe={pen:.6f} mesh_curv={curv:.6f} mesh_col={mesh_space_col} "
                    f"rig_col={rig_space_col} sag={sag_loss:.6f} pose_reg={pose_reg:.6f} "
                    f"rig_total={sag_loss + pose_reg:.6f} rig_lr={lr:.8g}",
                    flush=True,
                )
        with profiler.measure("round_io"):
            if save_every > 0 and iteration % save_every == 0:
                for stage, points in (("proxy", proxy), ("rig", vertices)):
                    tag = f"{iteration:04d}_{stage}"
                    write_obj_sequence(path / f"iter_{tag}", name, tag, points, model.faces)

    with profiler.measure("final_io"):
        write_obj_sequence(path / "proxy_final", name, "proxy_final", proxy, model.faces)
        for tag, points, transforms in (
            ("final", vertices, bones),
            ("best", best_vertices, best_bones),
        ):
            save_sequence_checkpoint(path / tag, data, points, transforms)
            write_obj_sequence(path / tag, name, tag, points, model.faces)
        torch.save(
            {
                "local_delta_axis_angle": delta.cpu(),
                "delta_parameter": controls.detach().cpu(),
                "bone_global_transform": bones.cpu(),
                "best_bone_global_transform": best_bones.cpu(),
                "best_iter": best_iter,
                "best_collisions": best_count,
            },
            path / f"{name}_repair_state.pt",
        )
    profiler.save(path / "stage-profile.json")
    print(f"Done. Best rig-space sequence at iter={best_iter}, collisions={best_count}.", flush=True)

    if config.get("build_compare_animation", True):
        export_glb_animation(config, mode="compare")
    if config.get("export_repaired_glb", False):
        export_glb_animation(config, mode="repaired")
    return path
