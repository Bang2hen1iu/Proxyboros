# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# Copyright (c) 2026 Bangzhen Liu

import math

import torch


def bspline_control_count(num_frames, control_interval, degree=3):
    if num_frames <= 0:
        raise ValueError("num_frames must be positive.")
    if control_interval <= 0:
        raise ValueError("control_interval must be positive.")
    if degree < 0:
        raise ValueError("degree must be non-negative.")
    if num_frames == 1:
        return 1
    return min(num_frames, math.ceil(num_frames / int(control_interval)) + int(degree))


def _bspline_knots(num_ctrl, degree, dtype, device):
    interior_count = num_ctrl - degree - 1
    pieces = [torch.zeros(degree + 1, dtype=dtype, device=device)]
    if interior_count > 0:
        pieces.append(
            torch.arange(1, interior_count + 1, dtype=dtype, device=device)
            / float(interior_count + 1)
        )
    pieces.append(torch.ones(degree + 1, dtype=dtype, device=device))
    return torch.cat(pieces)


def build_bspline_basis(num_frames, control_interval, degree=3, dtype=torch.float32, device=None):
    num_ctrl = bspline_control_count(num_frames, control_interval, degree)
    degree = min(int(degree), num_ctrl - 1)
    if num_ctrl == 1:
        return torch.ones(int(num_frames), 1, dtype=dtype, device=device)

    knots = _bspline_knots(num_ctrl, degree, dtype, device)
    times = (
        torch.arange(int(num_frames), dtype=dtype, device=device) / float(num_frames - 1)
    ).view(-1, 1)
    basis = ((times >= knots[:-1]) & (times < knots[1:])).to(dtype=dtype)
    for current_degree in range(1, degree + 1):
        left_den = knots[current_degree:-1] - knots[: -(current_degree + 1)]
        right_den = knots[current_degree + 1 :] - knots[1:-current_degree]
        left_num = times - knots[: -(current_degree + 1)]
        right_num = knots[current_degree + 1 :] - times
        left = torch.where(
            left_den > 0.0, left_num / left_den.clamp_min(1e-12), torch.zeros_like(left_num)
        )
        right = torch.where(
            right_den > 0.0, right_num / right_den.clamp_min(1e-12), torch.zeros_like(right_num)
        )
        basis = left * basis[:, :-1] + right * basis[:, 1:]

    basis = basis[:, :num_ctrl]
    basis[-1] = 0.0
    basis[-1, -1] = 1.0
    return basis / basis.sum(dim=1, keepdim=True).clamp_min(1e-12)
