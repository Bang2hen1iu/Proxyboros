# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# Copyright (c) 2026 Bangzhen Liu

"""Single-sample and multi-GPU batch evaluation engine for Proxyboros."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
import faulthandler
import multiprocessing as mp
import os
from pathlib import Path
import time
from typing import Any

import torch

from src.core.collisions import CollisionContext
from src.core.io import load_npz, quad_to_tri
from src.core.pose import linear_blend_skinning
from src.evaluation.metrics import (
    METRIC_NAMES,
    compute_pvr,
    compute_repair_metrics,
    self_intersection_pair_ids_by_frame,
    tpose_self_intersection_ignore_pair_ids,
    vertex_accelerations,
)
from src.evaluation.part_penetration import (
    build_part_penetration_context,
    compute_part_penetration_sequence,
)


CHECKPOINT_NAMES = ("initial", "best")
CHECKPOINT_FILES = ("skeleton_tpose.npz", "skeleton_sequence.npz")

PART_PENETRATION_OPTION_NAMES = (
    "part_preset",
    "cut_mode",
    "threshold",
    "voxel_resolution",
    "voxel_size",
    "max_points_per_pair",
    "min_overlap_volume",
    "candidate_mode",
    "bvh_device",
    "bvh_max_collisions",
    "compute_depth",
    "inside_backend",
    "inside_threads",
    "workers",
    "parallel_backend",
    "mp_start_method",
)


def default_part_penetration_options() -> dict[str, Any]:
    return {
        "part_preset": "smplh",
        "cut_mode": "iso",
        "threshold": 0.5,
        "voxel_resolution": 160.0,
        "voxel_size": None,
        "max_points_per_pair": 200000,
        "min_overlap_volume": 0.0,
        "candidate_mode": "aabb",
        "bvh_device": "auto",
        "bvh_max_collisions": 32,
        "compute_depth": False,
        "inside_backend": "auto",
        "inside_threads": 1,
        "workers": 1,
        "parallel_backend": "auto",
        "mp_start_method": "spawn",
    }


def load_checkpoint(checkpoint_dir: str | Path, device: torch.device | str) -> dict[str, Any]:
    checkpoint_dir = Path(checkpoint_dir)
    tpose = load_npz(checkpoint_dir / "skeleton_tpose.npz")
    sequence = load_npz(checkpoint_dir / "skeleton_sequence.npz")

    faces_np = tpose["mesh_faces"]
    if faces_np.shape[1] == 4:
        faces_np = quad_to_tri(faces_np)

    rest_vertices = torch.tensor(tpose["mesh_vertices"], dtype=torch.float32, device=device)
    faces = torch.tensor(faces_np, dtype=torch.long, device=device)
    skinning_weights = torch.tensor(tpose["skinning_weights"], dtype=torch.float32, device=device)
    parents = torch.tensor(tpose["parents"], dtype=torch.long, device=device)
    rest_bone_global = torch.tensor(
        tpose["bone_global_transforms"], dtype=torch.float32, device=device
    )
    bone_names = tuple(str(name) for name in tpose["bone_names"].tolist())
    bone_global = torch.tensor(
        sequence["bone_global_transforms"], dtype=torch.float32, device=device
    )

    if "mesh_vertices_sequence" in sequence:
        vertices = torch.tensor(
            sequence["mesh_vertices_sequence"], dtype=torch.float32, device=device
        )
    else:
        skinning_transform = bone_global @ torch.linalg.inv(rest_bone_global)[None]
        vertices = linear_blend_skinning(rest_vertices, skinning_weights, skinning_transform)

    return {
        "vertices": vertices,
        "faces": faces,
        "bone_global": bone_global,
        "rest_vertices": rest_vertices,
        "rest_bone_global": rest_bone_global,
        "skinning_weights": skinning_weights,
        "bone_names": bone_names,
        "parents": parents,
    }


def validate_checkpoint_compatibility(initial: dict[str, Any], best: dict[str, Any]) -> None:
    if initial["vertices"].shape != best["vertices"].shape:
        raise ValueError("initial and best vertices must have the same [T, V, 3] shape.")
    if initial["bone_global"].shape != best["bone_global"].shape:
        raise ValueError("initial and best bone_global transforms must have the same shape.")
    if not torch.equal(initial["faces"], best["faces"]):
        raise ValueError("initial and best faces/topology must match.")
    if initial["bone_names"] != best["bone_names"]:
        raise ValueError("initial and best bone_names must match.")
    if not torch.equal(initial["parents"], best["parents"]):
        raise ValueError("initial and best parents must match.")
    for key in ("rest_vertices", "rest_bone_global", "skinning_weights"):
        if initial[key].shape != best[key].shape or not torch.allclose(initial[key], best[key]):
            raise ValueError(f"initial and best {key} must match.")


def normalize_checkpoint_pair(initial: dict[str, Any], best: dict[str, Any]) -> dict[str, Any]:
    """Normalize coordinates by the initial T-pose bounding-box center and diagonal."""
    lower = initial["rest_vertices"].amin(dim=0)
    upper = initial["rest_vertices"].amax(dim=0)
    center = (lower + upper) / 2.0
    scale = torch.linalg.vector_norm(upper - lower)
    if not bool(torch.isfinite(scale)) or float(scale) <= 0:
        raise ValueError("Initial T-pose bounding-box diagonal must be finite and positive.")

    for checkpoint in (initial, best):
        for key in ("vertices", "rest_vertices"):
            checkpoint[key] = (checkpoint[key] - center) / scale
        for key in ("bone_global", "rest_bone_global"):
            transform = checkpoint[key].clone()
            transform[..., :3, 3] = (transform[..., :3, 3] - center) / scale
            checkpoint[key] = transform

    return {
        "enabled": True,
        "method": "initial_tpose_bbox_diagonal",
        "center": center.detach().cpu().tolist(),
        "scale": float(scale.detach().cpu()),
    }


def _timed_step(enabled, experiment, label, timings, func, *args, **kwargs):
    if enabled:
        print(f"[timing] {experiment}: start {label}", flush=True)
    start = time.perf_counter()
    result = func(*args, **kwargs)
    elapsed = time.perf_counter() - start
    timings[label] = elapsed
    if enabled:
        print(f"[timing] {experiment}: done {label} {elapsed:.3f}s", flush=True)
    return result


def _configure_part_timing(context, enabled, label):
    args = context["args"]
    args.timing = bool(enabled)
    args.timing_label = label
    if enabled:
        args.profile = True


def compute_experiment_metrics(
    exp_dir: str | Path,
    device: torch.device | str = "cuda",
    max_collisions: int = 64,
    tpose_max_collisions: int | None = None,
    part_penetration_options: dict[str, Any] | None = None,
    penetration_volume_epsilon: float = 1e-12,
    timing: bool = False,
    skip_part_penetration: bool = False,
    ignore_tpose_collisions: bool = False,
    tpose_collision_whitelist_ring: int = 1,
    normalize_vertices: bool = False,
) -> dict[str, Any]:
    exp_dir = Path(exp_dir)
    part_options = part_penetration_options or default_part_penetration_options()

    timings: dict[str, float] = {}
    initial = _timed_step(
        timing, exp_dir.name, "load initial", timings, load_checkpoint, exp_dir / "initial", device
    )
    best = _timed_step(
        timing, exp_dir.name, "load best", timings, load_checkpoint, exp_dir / "best", device
    )
    validate_checkpoint_compatibility(initial, best)
    normalization = (
        normalize_checkpoint_pair(initial, best) if normalize_vertices else {"enabled": False}
    )

    if tpose_collision_whitelist_ring < 0:
        raise ValueError("tpose_collision_whitelist_ring must be non-negative.")

    tpose_pair_ids = None
    if ignore_tpose_collisions:
        tpose_cap = max_collisions if tpose_max_collisions is None else tpose_max_collisions
        tpose_context = CollisionContext(max_collisions=tpose_cap)
        tpose_pair_ids = _timed_step(
            timing,
            exp_dir.name,
            "tpose whitelist",
            timings,
            tpose_self_intersection_ignore_pair_ids,
            initial["rest_vertices"],
            initial["faces"],
            max_collisions=tpose_cap,
            collision_context=tpose_context,
            ring=tpose_collision_whitelist_ring,
        )

    eval_context = CollisionContext(max_collisions=max_collisions, ignored_pair_ids=tpose_pair_ids)
    initial_pair_ids_by_frame = _timed_step(
        timing,
        exp_dir.name,
        "initial collisions",
        timings,
        self_intersection_pair_ids_by_frame,
        initial["vertices"],
        initial["faces"],
        tpose_pair_ids,
        max_collisions=max_collisions,
        collision_context=eval_context,
    )
    initial_accelerations = vertex_accelerations(initial["vertices"])

    pvr: float | None = None
    if not skip_part_penetration:
        part_context = _timed_step(
            timing,
            exp_dir.name,
            "build part partition",
            timings,
            build_part_penetration_context,
            initial["rest_vertices"],
            initial["faces"],
            initial["skinning_weights"],
            initial["bone_names"],
            **part_options,
        )
        _configure_part_timing(part_context, timing, f"{exp_dir.name}: initial")
        initial_part_pen = _timed_step(
            timing,
            exp_dir.name,
            "initial part penetration",
            timings,
            compute_part_penetration_sequence,
            initial["vertices"],
            part_context,
        )
        _configure_part_timing(part_context, timing, f"{exp_dir.name}: best")
        best_part_pen = _timed_step(
            timing,
            exp_dir.name,
            "best part penetration",
            timings,
            compute_part_penetration_sequence,
            best["vertices"],
            part_context,
        )
        ref_vol = initial_part_pen["summary"].get("penetration_volume_total")
        best_vol = best_part_pen["summary"].get("penetration_volume_total")
        pvr = compute_pvr(ref_vol, best_vol, penetration_volume_epsilon)

    metrics = _timed_step(
        timing,
        exp_dir.name,
        "repair metrics",
        timings,
        compute_repair_metrics,
        best["vertices"],
        initial["vertices"],
        best["bone_global"],
        initial["bone_global"],
        initial["faces"],
        ignored_pair_ids=tpose_pair_ids,
        max_collisions=max_collisions,
        initial_pair_ids_by_frame=initial_pair_ids_by_frame,
        collision_context=eval_context,
        reference_accelerations=initial_accelerations,
        pvr=pvr,
    )

    result: dict[str, Any] = {
        "experiment": exp_dir.name,
        "metrics": {name: metrics[name] for name in METRIC_NAMES},
        "normalization": normalization,
    }
    if timing:
        result["timing_sec"] = timings
    return result


def _set_cuda_device(device: str) -> None:
    if not str(device).startswith("cuda") or not torch.cuda.is_available():
        return
    if ":" in str(device):
        torch.cuda.set_device(int(str(device).split(":", 1)[1]))


def _options_for_device(options: dict[str, Any], device: str) -> dict[str, Any]:
    result = dict(options)
    if (
        result.get("candidate_mode") == "bvh"
        and result.get("bvh_device") == "auto"
        and str(device).startswith("cuda")
    ):
        result["bvh_device"] = str(device)
    return result


def parse_devices(value: str | list[str]) -> list[str]:
    items = value.split(",") if isinstance(value, str) else value
    devices = []
    for item in items:
        item = str(item).strip()
        if not item:
            continue
        devices.append(f"cuda:{item}" if item.isdigit() else item)
    if not devices:
        raise ValueError("At least one device is required.")
    return devices


def missing_checkpoint_files(exp_dir: str | Path) -> list[str]:
    exp_dir = Path(exp_dir)
    missing = []
    for name in CHECKPOINT_NAMES:
        for filename in CHECKPOINT_FILES:
            path = exp_dir / name / filename
            if not path.exists():
                missing.append(str(path.relative_to(exp_dir)))
    return missing


def _compute_experiment_task(
    exp_dir: str | Path,
    device: str,
    max_collisions: int,
    tpose_max_collisions: int | None,
    part_penetration_options: dict[str, Any],
    penetration_volume_epsilon: float,
    timing: bool = False,
    dump_after: int = 0,
    skip_part_penetration: bool = False,
    ignore_tpose_collisions: bool = False,
    tpose_collision_whitelist_ring: int = 1,
    normalize_vertices: bool = False,
) -> dict[str, Any]:
    exp_dir = Path(exp_dir)
    start = time.perf_counter()
    _set_cuda_device(device)
    if dump_after > 0:
        faulthandler.enable(all_threads=True)
        faulthandler.dump_traceback_later(int(dump_after), repeat=True)
    if timing:
        print(
            f"[timing] {exp_dir.name}: worker pid={os.getpid()} device={device} start",
            flush=True,
        )
    try:
        result = compute_experiment_metrics(
            exp_dir,
            device=device,
            max_collisions=max_collisions,
            tpose_max_collisions=tpose_max_collisions,
            part_penetration_options=_options_for_device(part_penetration_options, device),
            penetration_volume_epsilon=penetration_volume_epsilon,
            timing=timing,
            skip_part_penetration=skip_part_penetration,
            ignore_tpose_collisions=ignore_tpose_collisions,
            tpose_collision_whitelist_ring=tpose_collision_whitelist_ring,
            normalize_vertices=normalize_vertices,
        )
        if dump_after > 0:
            faulthandler.cancel_dump_traceback_later()
        if timing:
            print(
                f"[timing] {exp_dir.name}: total {time.perf_counter() - start:.3f}s",
                flush=True,
            )
        return {"ok": True, "metrics": result}
    except Exception as exc:
        if dump_after > 0:
            faulthandler.cancel_dump_traceback_later()
        return {"ok": False, "failure": {"experiment": exp_dir.name, "reason": str(exc)}}


def _mean_and_variance(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return {"mean": None, "variance": None, "count": 0}
    mean = sum(values) / len(values)
    variance = sum((v - mean) ** 2 for v in values) / len(values)
    return {"mean": mean, "variance": variance, "count": len(values)}


def summarize_metrics(experiments: list[dict[str, Any]]) -> dict[str, dict[str, float | int | None]]:
    summary: dict[str, dict[str, float | int | None]] = {}
    for name in METRIC_NAMES:
        values = [
            float(exp["metrics"][name])
            for exp in experiments
            if exp["metrics"].get(name) is not None
        ]
        summary[name] = _mean_and_variance(values)
    return summary


def _format_metric_value(value: Any) -> str:
    if value is None:
        return "NA"
    return f"{float(value):.6f}"


def write_evaluation_results_txt(
    output_dir: Path,
    experiments: list[dict[str, Any]],
    summary: dict[str, Any],
    normalize_vertices: bool = False,
) -> Path:
    output_path = output_dir / "evaluation_results.txt"
    lines = []
    if normalize_vertices:
        lines.append(
            "# normalization=initial_tpose_bbox_diagonal; coordinates and length-based metrics use normalized units"
        )
    for exp in sorted(experiments, key=lambda item: item["experiment"]):
        fields = [
            f"{name}={_format_metric_value(exp['metrics'].get(name))}" for name in METRIC_NAMES
        ]
        lines.append("\t".join([exp["experiment"], *fields]))
    avg_fields = [f"sample_count={len(experiments)}"]
    avg_fields.extend(
        f"{name}={_format_metric_value(summary[name]['mean'])}" for name in METRIC_NAMES
    )
    lines.append("\t".join(["__AVERAGE__", *avg_fields]))
    temp_path = output_path.with_name(output_path.name + ".tmp")
    temp_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    temp_path.replace(output_path)
    return output_path


def compute_batch_metrics(
    parent_dir: str | Path,
    device: torch.device | str = "cuda",
    max_collisions: int = 64,
    tpose_max_collisions: int | None = None,
    part_penetration_options: dict[str, Any] | None = None,
    penetration_volume_epsilon: float = 1e-12,
    devices: list[str] | None = None,
    sample_workers: int = 0,
    sample_mp_start_method: str = "spawn",
    timing: bool = False,
    dump_after: int = 0,
    skip_part_penetration: bool = False,
    ignore_tpose_collisions: bool = False,
    tpose_collision_whitelist_ring: int = 1,
    normalize_vertices: bool = False,
) -> dict[str, Any]:
    parent_dir = Path(parent_dir).expanduser()
    if not parent_dir.is_dir():
        raise NotADirectoryError(parent_dir)

    part_options = part_penetration_options or default_part_penetration_options()
    device_names = parse_devices(devices) if devices is not None else [str(device)]

    experiments: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    failed: list[dict[str, str]] = []
    experiment_dirs = []
    for exp_dir in sorted(path for path in parent_dir.iterdir() if path.is_dir()):
        missing = missing_checkpoint_files(exp_dir)
        if missing:
            skipped.append(
                {
                    "experiment": exp_dir.name,
                    "reason": "missing checkpoint files: " + ", ".join(missing),
                }
            )
            continue
        experiment_dirs.append(exp_dir)

    requested_workers = len(device_names) if int(sample_workers) <= 0 else int(sample_workers)
    worker_count = min(max(requested_workers, 1), len(experiment_dirs)) if experiment_dirs else 1
    print(
        f"Evaluating {len(experiment_dirs)} sample(s) across {worker_count} worker(s): "
        f"{', '.join(device_names)}",
        flush=True,
    )

    if worker_count <= 1:
        for index, exp_dir in enumerate(experiment_dirs):
            sample_device = device_names[index % len(device_names)]
            print(f"Evaluating {exp_dir.name} on {sample_device}", flush=True)
            res = _compute_experiment_task(
                exp_dir,
                sample_device,
                max_collisions,
                tpose_max_collisions,
                part_options,
                penetration_volume_epsilon,
                timing,
                dump_after,
                skip_part_penetration,
                ignore_tpose_collisions,
                tpose_collision_whitelist_ring,
                normalize_vertices,
            )
            if res["ok"]:
                experiments.append(res["metrics"])
            else:
                failed.append(res["failure"])
                print(
                    f"Fail {res['failure']['experiment']}: {res['failure']['reason']}", flush=True
                )
    else:
        tasks = [
            (
                exp_dir,
                device_names[index % len(device_names)],
                max_collisions,
                tpose_max_collisions,
                part_options,
                penetration_volume_epsilon,
                timing,
                dump_after,
                skip_part_penetration,
                ignore_tpose_collisions,
                tpose_collision_whitelist_ring,
                normalize_vertices,
            )
            for index, exp_dir in enumerate(experiment_dirs)
        ]
        with ProcessPoolExecutor(
            max_workers=worker_count,
            mp_context=mp.get_context(sample_mp_start_method),
        ) as executor:
            futures = [executor.submit(_compute_experiment_task, *task) for task in tasks]
            for future in as_completed(futures):
                try:
                    res = future.result()
                except BrokenProcessPool as exc:
                    failed.append({"experiment": "__pool__", "reason": str(exc)})
                    print(f"Fail process pool: {exc}", flush=True)
                    break
                if res["ok"]:
                    experiments.append(res["metrics"])
                    print(f"Done {res['metrics']['experiment']}", flush=True)
                else:
                    failed.append(res["failure"])
                    print(
                        f"Fail {res['failure']['experiment']}: {res['failure']['reason']}",
                        flush=True,
                    )

    experiments.sort(key=lambda item: item["experiment"])
    summary = summarize_metrics(experiments)
    metrics_mean = {name: summary[name]["mean"] for name in METRIC_NAMES}
    txt_path = write_evaluation_results_txt(
        parent_dir, experiments, summary, normalize_vertices=normalize_vertices
    )
    return {
        "parent_dir": str(parent_dir.resolve()),
        "checkpoint_order": list(CHECKPOINT_NAMES),
        "metric_names": list(METRIC_NAMES),
        "metrics_mean": metrics_mean,
        "summary": summary,
        "evaluation_config": {
            "max_collisions": int(max_collisions),
            "tpose_max_collisions": tpose_max_collisions,
            "penetration_volume_epsilon": float(penetration_volume_epsilon),
            "part_penetration": part_options,
            "skip_part_penetration": bool(skip_part_penetration),
            "ignore_tpose_collisions": bool(ignore_tpose_collisions),
            "tpose_collision_whitelist_ring": int(tpose_collision_whitelist_ring),
            "normalize_vertices": bool(normalize_vertices),
            "devices": device_names,
            "sample_workers": worker_count,
            "sample_mp_start_method": sample_mp_start_method,
            "timing": bool(timing),
            "dump_after": int(dump_after),
        },
        "experiments": experiments,
        "skipped_experiments": skipped,
        "failed_experiments": failed,
        "evaluation_results_txt": str(txt_path),
    }
