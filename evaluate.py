# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# Copyright (c) 2026 Bangzhen Liu

"""Unified single-sample and multi-GPU batch evaluation CLI for Proxyboros."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import torch

from src.evaluation.runner import (
    PART_PENETRATION_OPTION_NAMES,
    compute_batch_metrics,
    compute_experiment_metrics,
    parse_devices,
    summarize_metrics,
    write_evaluation_results_txt,
)


def _apply_preset(args: argparse.Namespace) -> None:
    if args.preset == "smplh":
        if args.max_collisions is None:
            args.max_collisions = 64
        if args.tpose_max_collisions is None:
            args.tpose_max_collisions = 64
        if args.skip_part_penetration is None:
            args.skip_part_penetration = False
        if args.ignore_tpose_collisions is None:
            args.ignore_tpose_collisions = False
        if args.normalize_vertices is None:
            args.normalize_vertices = False
    elif args.preset == "nonsmpl":
        if args.max_collisions is None:
            args.max_collisions = 128
        if args.tpose_max_collisions is None:
            args.tpose_max_collisions = 128
        if args.skip_part_penetration is None:
            args.skip_part_penetration = True
        if args.ignore_tpose_collisions is None:
            args.ignore_tpose_collisions = True
        if args.normalize_vertices is None:
            args.normalize_vertices = True
    else:
        if args.max_collisions is None:
            args.max_collisions = 64
        if args.skip_part_penetration is None:
            args.skip_part_penetration = False
        if args.ignore_tpose_collisions is None:
            args.ignore_tpose_collisions = False
        if args.normalize_vertices is None:
            args.normalize_vertices = False


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "--exp-dir",
        type=Path,
        help="Single sample output directory containing initial/ and best/ checkpoints.",
    )
    target.add_argument(
        "--parent-dir",
        type=Path,
        help="Parent directory containing multiple sample output directories.",
    )
    parser.add_argument(
        "--preset",
        choices=("smplh", "nonsmpl"),
        help="Evaluation preset: 'smplh' (SMPL/SMPL-H with PVR) or 'nonsmpl' (normalized, T-pose whitelist, skip PVR).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="JSON output path (defaults to <exp-dir>/metrics.json or <parent-dir>/metrics.json).",
    )
    parser.add_argument("--device", default="cuda", help="Torch device for single-process runs.")
    parser.add_argument(
        "--devices",
        help="Comma-separated devices for multi-GPU batch runs (e.g. 0,1,2,3 or cuda:0,cuda:1).",
    )
    parser.add_argument(
        "--sample-workers",
        type=int,
        default=0,
        help="Parallel sample workers in batch mode (default: one per --devices entry).",
    )
    parser.add_argument(
        "--sample-mp-start-method",
        choices=("spawn", "fork", "forkserver"),
        default="spawn",
    )
    parser.add_argument("--max-collisions", type=int, default=None)
    parser.add_argument("--tpose-max-collisions", type=int, default=None)
    parser.add_argument(
        "--ignore-tpose-collisions",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Ignore cross-component T-pose assembly intersections.",
    )
    parser.add_argument("--tpose-collision-whitelist-ring", type=int, default=1)
    parser.add_argument(
        "--normalize-vertices",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Normalize coordinates by initial T-pose bounding-box diagonal.",
    )
    parser.add_argument(
        "--skip-part-penetration",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Skip volumetric part penetration (PVR) computation.",
    )
    parser.add_argument("--part-preset", choices=("bones", "smplh"), default="smplh")
    parser.add_argument("--cut-mode", choices=("face", "iso"), default="iso")
    parser.add_argument("--threshold", type=float, default=0.5)
    parser.add_argument("--voxel-resolution", type=float, default=160.0)
    parser.add_argument("--voxel-size", type=float, default=None)
    parser.add_argument("--max-points-per-pair", type=int, default=200000)
    parser.add_argument("--min-overlap-volume", type=float, default=0.0)
    parser.add_argument("--candidate-mode", choices=("aabb", "bvh"), default="aabb")
    parser.add_argument("--bvh-device", choices=("auto", "cpu", "cuda"), default="auto")
    parser.add_argument("--bvh-max-collisions", type=int, default=32)
    parser.add_argument("--compute-depth", action="store_true")
    parser.add_argument(
        "--inside-backend",
        choices=("auto", "numpy", "open3d"),
        default="auto",
        help="Occupancy backend for PVR ('auto' uses open3d if installed, else numpy).",
    )
    parser.add_argument("--inside-threads", type=int, default=1)
    parser.add_argument("--workers", type=int, default=1, help="Per-sample frame workers for PVR.")
    parser.add_argument("--parallel-backend", choices=("auto", "thread", "process"), default="auto")
    parser.add_argument("--mp-start-method", choices=("spawn", "fork", "forkserver"), default="spawn")
    parser.add_argument("--penetration-volume-epsilon", type=float, default=1e-12)
    parser.add_argument("--timing", action="store_true")
    parser.add_argument("--dump-after", type=int, default=0)
    args = parser.parse_args()
    _apply_preset(args)
    return args


def main() -> None:
    args = parse_args()
    device = torch.device(
        args.device if args.device == "cpu" or torch.cuda.is_available() else "cpu"
    )
    part_options = {name: getattr(args, name) for name in PART_PENETRATION_OPTION_NAMES}

    if args.exp_dir is not None:
        exp_dir = args.exp_dir.expanduser()
        metrics = compute_experiment_metrics(
            exp_dir,
            device=device,
            max_collisions=args.max_collisions,
            tpose_max_collisions=args.tpose_max_collisions,
            part_penetration_options=part_options,
            penetration_volume_epsilon=args.penetration_volume_epsilon,
            timing=args.timing,
            skip_part_penetration=args.skip_part_penetration,
            ignore_tpose_collisions=args.ignore_tpose_collisions,
            tpose_collision_whitelist_ring=args.tpose_collision_whitelist_ring,
            normalize_vertices=args.normalize_vertices,
        )
        output_path = args.output if args.output is not None else exp_dir / "metrics.json"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
        summary = summarize_metrics([metrics])
        txt_path = write_evaluation_results_txt(
            output_path.parent, [metrics], summary, normalize_vertices=args.normalize_vertices
        )
        print(json.dumps(metrics["metrics"], indent=2))
        print(f"Wrote {output_path}")
        print(f"Wrote {txt_path}")
        return

    parent_dir = args.parent_dir.expanduser()
    metrics = compute_batch_metrics(
        parent_dir,
        device=device,
        max_collisions=args.max_collisions,
        tpose_max_collisions=args.tpose_max_collisions,
        part_penetration_options=part_options,
        penetration_volume_epsilon=args.penetration_volume_epsilon,
        devices=parse_devices(args.devices) if args.devices is not None else None,
        sample_workers=args.sample_workers,
        sample_mp_start_method=args.sample_mp_start_method,
        timing=args.timing,
        dump_after=args.dump_after,
        skip_part_penetration=args.skip_part_penetration,
        ignore_tpose_collisions=args.ignore_tpose_collisions,
        tpose_collision_whitelist_ring=args.tpose_collision_whitelist_ring,
        normalize_vertices=args.normalize_vertices,
    )
    output_path = args.output if args.output is not None else parent_dir / "metrics.json"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(metrics["metrics_mean"], indent=2))
    print(f"Wrote {output_path}")
    print(f"Wrote {metrics['evaluation_results_txt']}")


if __name__ == "__main__":
    main()
