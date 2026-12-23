# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# Copyright (c) 2026 Bangzhen Liu

"""Opt-in stage wall timing; CUDA synchronization is confined to profiling."""

from contextlib import contextmanager, nullcontext
import json
from pathlib import Path
from time import perf_counter

import torch


class StageProfiler:
    def __init__(self, enabled, device):
        self.enabled = enabled
        self.device = torch.device(device)
        self.records = {}
        if enabled and self.device.type == "cuda":
            torch.cuda.reset_peak_memory_stats(self.device)

    @contextmanager
    def measure(self, name):
        if not self.enabled:
            yield
            return
        if self.device.type == "cuda":
            torch.cuda.synchronize(self.device)
        start = perf_counter()
        yield
        if self.device.type == "cuda":
            torch.cuda.synchronize(self.device)
        self.records.setdefault(name, []).append(perf_counter() - start)

    def save(self, path):
        if not self.enabled:
            return
        result = {
            name: {
                "count": len(values),
                "total_sec": sum(values),
                "mean_sec": sum(values) / len(values),
            }
            for name, values in self.records.items()
        }
        peak = torch.cuda.max_memory_allocated(self.device) if self.device.type == "cuda" else None
        Path(path).write_text(
            json.dumps(
                {"device": str(self.device), "stages": result, "peak_vram_bytes": peak}, indent=2
            )
        )


def profile_scope(profiler, name):
    return profiler.measure(name) if profiler is not None and profiler.enabled else nullcontext()
