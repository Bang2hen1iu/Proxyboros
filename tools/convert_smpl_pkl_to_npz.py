#!/usr/bin/env python
# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# Copyright (c) 2026 Bangzhen Liu

"""Convert a trusted SMPL pickle (.pkl) to plain NumPy arrays (.npz); requires NumPy, SciPy, Chumpy."""

import argparse
import json
import pickle
from pathlib import Path

import numpy as np
from scipy import sparse


def convert(source: Path, destination: Path) -> None:
    with Path(source).open("rb") as stream:
        model = pickle.load(stream, encoding="latin1")

    arrays = {}
    for key, value in model.items():
        if sparse.issparse(value):
            value = value.toarray()
        elif hasattr(value, "r"):
            value = value.r
        elif isinstance(value, dict):
            value = json.dumps(value, ensure_ascii=True, sort_keys=True)
        if key in ("bs_style", "bs_type") and isinstance(value, str):
            value = value.encode("ascii")
        array = np.asarray(value)
        if key == "kintree_table":
            array = array.astype(np.int64)
        if array.dtype.hasobject:
            raise TypeError(f"{key} cannot be stored without pickling")
        arrays[key] = array

    destination.parent.mkdir(parents=True, exist_ok=True)
    with Path(destination).open("xb") as stream:
        np.savez_compressed(stream, **arrays)
    with np.load(destination, allow_pickle=False) as restored:
        assert set(restored.files) == set(arrays)
        for key, expected in arrays.items():
            actual = restored[key]
            assert actual.dtype == expected.dtype, key
            np.testing.assert_array_equal(actual, expected, err_msg=key)
        if "pose_training_info" in model:
            assert json.loads(restored["pose_training_info"].item()) == model["pose_training_info"]
    print(f"Saved and verified {len(arrays)} fields: {destination}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Input SMPL .pkl path")
    parser.add_argument("destination", type=Path, help="Output .npz path (must not exist)")
    args = parser.parse_args()
    convert(args.source, args.destination)
