# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# Copyright (c) 2026 Bangzhen Liu

"""Run Proxyboros dynamic self-intersection repair on a dataset (or selected samples)."""

import argparse
from pathlib import Path
from string import Template

import yaml

from src.pipeline import repair

DEFAULT_CONFIG = Path(__file__).parent / "configs" / "base_smplh.yaml"


def load_config(args):
    config = yaml.safe_load(args.base_config.read_text(encoding="utf-8"))
    if args.pose_correction_path is not None:
        config["pose_correction_path"] = (
            None
            if args.pose_correction_path.lower() in ("none", "null", "")
            else args.pose_correction_path
        )
    if args.no_glb:
        config["build_compare_animation"] = False
        config["export_repaired_glb"] = False
    if args.export_repaired_glb:
        config["export_repaired_glb"] = True
    if args.blender_binary:
        config["blender_binary"] = args.blender_binary
    if args.profile:
        config["profile_stages"] = True
    return config


def samples(args, base):
    folders = sorted(args.dataset_dir.glob("*/animation"))
    if args.include:
        missing = set(args.include) - {p.parent.name for p in folders}
        if missing:
            raise ValueError(f"Missing samples: {sorted(missing)}")
        folders = [p for p in folders if p.parent.name in args.include]
    if not folders:
        raise ValueError("No <sample>/animation folders found.")
    outputs = set()
    for folder in folders:
        for filename in ("skeleton_tpose.npz", "skeleton_sequence.npz"):
            if not (folder / filename).is_file():
                raise FileNotFoundError(folder / filename)
        config = dict(base, anim_dir=str(folder))
        config.setdefault("dataset", folder.resolve().parents[1].name)
        config.setdefault("sample_name", folder.parent.name)
        config.setdefault("expname", config["sample_name"])
        config.setdefault("base_config_name", args.base_config.stem)
        config["savepath"] = Template(config["savepath"]).substitute(config)
        output = Path(config["savepath"]).resolve()
        if output in outputs:
            raise ValueError(
                "Multiple samples share a savepath. Include ${sample_name} in the template."
            )
        outputs.add(output)
        yield config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset-dir",
        type=Path,
        required=True,
        help="Dataset directory containing <sample>/animation folders.",
    )
    parser.add_argument(
        "--base-config",
        type=Path,
        default=DEFAULT_CONFIG,
        help="Base YAML config (e.g. configs/base_smpl.yaml, base_smplh.yaml, base_nonsmpl.yaml).",
    )
    parser.add_argument("--include", nargs="+", help="Select specific sample names.")
    parser.add_argument(
        "--pose-correction-path",
        help="Path to SMPL/SMPL-H NPZ, or 'none' to disable pose correctives.",
    )
    parser.add_argument("--no-glb", action="store_true", help="Skip all Blender GLB exports.")
    parser.add_argument(
        "--export-repaired-glb",
        action="store_true",
        help="Also export a standalone repaired (best/) GLB animation.",
    )
    parser.add_argument("--blender-binary", help="Path to the Blender executable.")
    parser.add_argument("--profile", action="store_true", help="Record per-stage timings.")
    parser.add_argument("--dry-run", action="store_true", help="Print resolved jobs without running.")
    args = parser.parse_args()
    configs = list(samples(args, load_config(args)))
    for config in configs:
        print(f"{config['anim_dir']} -> {config['savepath']}", flush=True)
        if not args.dry_run:
            repair(config)


if __name__ == "__main__":
    main()
