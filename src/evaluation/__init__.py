# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# Copyright (c) 2026 Bangzhen Liu

"""Quantitative evaluation metrics for Proxyboros (PVR, IFR, SRS, VD, VAD, VAM)."""

from .metrics import (
    METRIC_NAMES,
    compute_ifr,
    compute_pvr,
    compute_repair_metrics,
    compute_srs,
    compute_vad_vam,
    compute_vd,
    self_intersection_pair_ids_by_frame,
    tpose_self_intersection_ignore_pair_ids,
    vertex_accelerations,
)

__all__ = [
    "METRIC_NAMES",
    "compute_ifr",
    "compute_pvr",
    "compute_repair_metrics",
    "compute_srs",
    "compute_vad_vam",
    "compute_vd",
    "self_intersection_pair_ids_by_frame",
    "tpose_self_intersection_ignore_pair_ids",
    "vertex_accelerations",
]
