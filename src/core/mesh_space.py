# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# Copyright (c) 2026 Bangzhen Liu

"""Mesh-Space Proxy Exploration (MSPE) in differential Laplacian coordinates."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import potpourri3d as pp3d
import torch
from cholespy import CholeskySolverF, MatrixType
from scipy import sparse

from .collisions import (
    batched_collision_pairs,
    collision_ignore_pair_ids_from_pairs,
    collision_pairs,
    face_adjacency,
    split_collision_pairs_by_component,
    valid_collision_mask,
)
from src.profiling import profile_scope


@dataclass
class MeshSpaceSystem:
    matrix: torch.Tensor
    laplacian: torch.Tensor
    curvature: torch.Tensor
    solver: CholeskySolverF

    def solve(self, rhs: torch.Tensor) -> torch.Tensor:
        result = torch.empty_like(rhs)
        self.solver.solve(rhs.contiguous(), result)
        return result


@dataclass
class MeshSpaceSupport:
    ignored_pair_ids: torch.Tensor | None
    virtual_laplacian: sparse.csc_matrix | None


def _ordered_cross_pair(first: int, second: int, component_ids: list[int]):
    first_component = component_ids[first]
    second_component = component_ids[second]
    if first_component == second_component:
        return None
    if first_component < second_component:
        return first, second, first_component, second_component
    return second, first, second_component, first_component


def _junction_groups(seed_records, adjacency: list[list[int]]):
    parent = list(range(len(seed_records)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        left_root = find(left)
        right_root = find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    neighborhoods = [{face, *adjacency[face]} for face, _, _, _ in seed_records]
    paired_neighborhoods = [{face, *adjacency[face]} for _, face, _, _ in seed_records]
    for left_index, left_record in enumerate(seed_records):
        left_face, right_face, left_comp, right_comp = left_record
        for right_index in range(left_index + 1, len(seed_records)):
            other_left, other_right, other_left_comp, other_right_comp = seed_records[right_index]
            if left_comp != other_left_comp or right_comp != other_right_comp:
                continue
            if (
                other_left in neighborhoods[left_index]
                and other_right in paired_neighborhoods[left_index]
            ) or (
                left_face in neighborhoods[right_index]
                and right_face in paired_neighborhoods[right_index]
            ):
                union(left_index, right_index)

    groups: dict[int, list] = {}
    for index, record in enumerate(seed_records):
        groups.setdefault(find(index), []).append(record)
    return list(groups.values())


def _weighted_edge_laplacian_scipy(
    vertex_count: int,
    edges: list[tuple[int, int]],
    weights: list[float],
) -> sparse.csc_matrix | None:
    if not edges:
        return None
    u = np.array([e[0] for e in edges], dtype=np.int64)
    v = np.array([e[1] for e in edges], dtype=np.int64)
    w = np.array(weights, dtype=np.float64)
    row = np.concatenate([u, v, u, v])
    col = np.concatenate([u, v, v, u])
    val = np.concatenate([w, w, -w, -w])
    return sparse.coo_matrix((val, (row, col)), shape=(vertex_count, vertex_count)).tocsc()


def build_virtual_laplacian(
    rest_vertices: torch.Tensor,
    faces: torch.Tensor,
    cross_pairs: torch.Tensor,
    face_component_ids: torch.Tensor,
    mode: str = "point_cloud",
) -> sparse.csc_matrix | None:
    """Build cross-component virtual propagation Laplacian for multi-component assets."""
    if cross_pairs.numel() == 0:
        return None

    vertex_count = int(rest_vertices.shape[0])
    if mode == "mutual_nn":
        faces_dev = faces.to(device=rest_vertices.device, dtype=torch.long)
        comp_dev = face_component_ids.to(device=rest_vertices.device, dtype=torch.long)
        edge_set: set[tuple[int, int]] = set()
        for first, second in cross_pairs.detach().cpu().tolist():
            first, second = int(first), int(second)
            if int(comp_dev[first]) == int(comp_dev[second]):
                continue
            left = faces_dev[first]
            right = faces_dev[second]
            distances = torch.cdist(rest_vertices[left], rest_vertices[right])
            left_to_right = distances.argmin(dim=1).detach().cpu().tolist()
            right_to_left = distances.argmin(dim=0).detach().cpu().tolist()
            for li, ri in enumerate(left_to_right):
                if int(right_to_left[ri]) == li:
                    u = int(left[li])
                    v = int(right[ri])
                    if u != v:
                        edge_set.add((min(u, v), max(u, v)))
        if not edge_set:
            return None
        edges = sorted(edge_set)
        verts_np = rest_vertices.detach().cpu().numpy()
        lengths = np.linalg.norm(
            verts_np[[e[0] for e in edges]] - verts_np[[e[1] for e in edges]], axis=1
        )
        lengths = np.maximum(lengths, 1.0e-12)
        weights = (lengths.mean() / lengths).tolist()
        return _weighted_edge_laplacian_scipy(vertex_count, edges, weights)

    if mode != "point_cloud":
        raise ValueError("virtual_topology_mode must be 'point_cloud' or 'mutual_nn'.")

    import robust_laplacian

    adjacency = face_adjacency(faces)
    faces_cpu = faces.to(dtype=torch.long).detach().cpu()
    component_ids = [int(value) for value in face_component_ids.detach().cpu().tolist()]
    seed_records = []
    for first, second in cross_pairs.detach().cpu().tolist():
        record = _ordered_cross_pair(int(first), int(second), component_ids)
        if record is not None:
            seed_records.append(record)

    edge_weights: dict[tuple[int, int], float] = {}
    vertices_cpu = rest_vertices.detach().cpu()
    for group in _junction_groups(seed_records, adjacency):
        group_edge_weights: dict[tuple[int, int], float] = {}
        left_core_faces = sorted({record[0] for record in group})
        right_core_faces = sorted({record[1] for record in group})
        left_ctx = sorted({f for core in left_core_faces for f in (core, *adjacency[core])})
        right_ctx = sorted({f for core in right_core_faces for f in (core, *adjacency[core])})
        left_core_verts = set(faces_cpu[left_core_faces].reshape(-1).tolist())
        right_core_verts = set(faces_cpu[right_core_faces].reshape(-1).tolist())
        ctx_verts = sorted(set(faces_cpu[left_ctx + right_ctx].reshape(-1).tolist()))
        if len(ctx_verts) < 2:
            continue

        points = vertices_cpu[ctx_verts].numpy()
        lap_pc, _ = robust_laplacian.point_cloud_laplacian(
            points,
            n_neighbors=min(30, max(len(ctx_verts) - 1, 1)),
        )
        coo = lap_pc.tocoo()
        for row, col, value in zip(coo.row, coo.col, coo.data):
            if int(row) == int(col):
                continue
            v_a = int(ctx_verts[int(row)])
            v_b = int(ctx_verts[int(col)])
            crosses = (v_a in left_core_verts and v_b in right_core_verts) or (
                v_a in right_core_verts and v_b in left_core_verts
            )
            if not crosses:
                continue
            weight = float(-value)
            if not np.isfinite(weight) or weight <= 0.0:
                continue
            edge = (v_a, v_b) if v_a < v_b else (v_b, v_a)
            group_edge_weights[edge] = max(group_edge_weights.get(edge, 0.0), weight)
        for edge, weight in group_edge_weights.items():
            edge_weights[edge] = edge_weights.get(edge, 0.0) + weight

    if not edge_weights:
        return None
    edges = sorted(edge_weights)
    weights = [edge_weights[edge] for edge in edges]
    return _weighted_edge_laplacian_scipy(vertex_count, edges, weights)


@torch.no_grad()
def build_mesh_space_support(
    rest_vertices: torch.Tensor,
    faces: torch.Tensor,
    search_tree,
    config: dict,
) -> MeshSpaceSupport:
    """Precompute optional T-pose collision whitelist and multi-component virtual Laplacian."""
    ignore_tpose = bool(config.get("ignore_tpose_collisions", False))
    virtual_enabled = bool(config.get("virtual_topology_enabled", False))
    ring = int(config.get("tpose_collision_whitelist_ring", 1))
    if ring < 0:
        raise ValueError("tpose_collision_whitelist_ring must be non-negative.")

    if not ignore_tpose and not virtual_enabled:
        return MeshSpaceSupport(ignored_pair_ids=None, virtual_laplacian=None)

    tpose_pairs = collision_pairs(rest_vertices, faces, search_tree)
    _, cross_pairs, face_component_ids = split_collision_pairs_by_component(tpose_pairs, faces)
    ignored_pair_ids = None
    if ignore_tpose:
        ignored_pair_ids = collision_ignore_pair_ids_from_pairs(tpose_pairs, faces, ring=ring)

    virtual_lap = None
    if virtual_enabled:
        virtual_lap = build_virtual_laplacian(
            rest_vertices,
            faces,
            cross_pairs,
            face_component_ids,
            mode=str(config.get("virtual_topology_mode", "point_cloud")),
        )
    return MeshSpaceSupport(ignored_pair_ids=ignored_pair_ids, virtual_laplacian=virtual_lap)


def signed_vertex_tpe(
    vertices: torch.Tensor,
    faces: torch.Tensor,
    pairs: torch.Tensor,
    valid_mask: torch.Tensor | None = None,
) -> torch.Tensor:
    """Signed vertex Tangent-Point Energy summed over valid colliding face pairs.

    Preserves per-frame target repetition order across frames with uneven pair counts.
    """
    valid = (pairs[..., 0] >= 0) if valid_mask is None else valid_mask
    counts = valid.sum(dim=1)
    if int(counts.sum()) == 0:
        return vertices.new_zeros(())

    frame, slot = valid.nonzero(as_tuple=True)
    start = (counts.cumsum(0) - counts)[frame]
    row = torch.arange(len(frame), device=frame.device) - start
    corners = 3 * row[:, None] + torch.arange(3, device=frame.device)
    target = start[:, None] + corners % counts[frame, None]

    # [valid_pairs, two directions, three corners, xyz]
    triangles = vertices[frame[:, None, None], faces[pairs[frame, slot]]]
    with torch.no_grad():
        raw = torch.cross(
            triangles[:, :, 1] - triangles[:, :, 0],
            triangles[:, :, 2] - triangles[:, :, 0],
            dim=-1,
        )
        areas = 0.5 * raw.norm(dim=-1)
        normals = torch.nn.functional.normalize(raw, dim=-1)
    centers = triangles.sum(dim=2) / 3.0
    source = triangles.transpose(1, 2)
    diff = centers.flip(1)[target] - source
    projection = (diff * normals.flip(1)[target]).sum(dim=-1)
    ratio = projection / torch.linalg.vector_norm(diff, dim=-1)
    return (areas.flip(1)[target] * ratio).sum()


@torch.no_grad()
def build_mesh_space_system(
    vertices: torch.Tensor,
    faces: torch.Tensor,
    alpha: float,
    virtual_laplacian: sparse.csc_matrix | None = None,
) -> MeshSpaceSystem:
    """Build and Cholesky-factor the block-diagonal differential system at the initial pose."""
    if not 0.0 <= alpha < 1.0:
        raise ValueError("laplacian_alpha must be in [0, 1).")
    faces_np = faces.detach().cpu().numpy()
    blocks = []
    for points in vertices.detach().cpu().numpy():
        lap_block = pp3d.cotan_laplacian(points, faces_np, denom_eps=1e-6)
        if virtual_laplacian is not None:
            lap_block = lap_block + virtual_laplacian
        blocks.append(lap_block)

    coo = sparse.block_diag(blocks, format="coo")
    indices = torch.as_tensor(np.stack([coo.row, coo.col]), dtype=torch.long)
    lap = (
        torch.sparse_coo_tensor(indices, coo.data, coo.shape)
        .coalesce()
        .float()
        .to(vertices.device)
    )
    n = coo.shape[0]
    diagonal = torch.arange(n, device=vertices.device)
    eye = torch.sparse_coo_tensor(
        torch.stack([diagonal, diagonal]),
        torch.ones(n, device=vertices.device),
        (n, n),
    )
    matrix = ((1.0 - alpha) * eye + alpha * lap).coalesce()
    rows, cols = matrix.indices()
    solver = CholeskySolverF(n, rows, cols, matrix.values(), MatrixType.COO)
    return MeshSpaceSystem(matrix, lap, lap @ vertices.reshape(-1, 3), solver)


def explore_mesh_proxy(
    vertices: torch.Tensor,
    system: MeshSpaceSystem,
    faces: torch.Tensor,
    search_tree,
    config: dict,
    ignored_pair_ids: torch.Tensor | None = None,
    profiler=None,
):
    """Run MSPE gradient steps in differential coordinates from the current rig-space mesh."""
    u = system.matrix @ vertices.reshape(-1, 3)
    mesh_space_iters = int(config["mesh_space_iters"])
    mesh_space_lr = float(config["mesh_space_lr"])
    curvature_weight = float(config["curvature_weight"])
    face_count = int(faces.shape[0])

    penetration = vertices.new_zeros(())
    curvature = vertices.new_zeros(())
    for _ in range(mesh_space_iters):
        with profile_scope(profiler, "mesh_space_decode"):
            points = system.solve(u).view_as(vertices).requires_grad_()
        with profile_scope(profiler, "mesh_space_bvh"):
            pairs = batched_collision_pairs(points.detach(), faces, search_tree)
            valid = valid_collision_mask(pairs, face_count, ignored_pair_ids)
        with profile_scope(profiler, "mesh_space_tpe"):
            penetration = signed_vertex_tpe(points, faces, pairs, valid_mask=valid)
        with profile_scope(profiler, "mesh_space_regularization_step"):
            # Sum per-frame means so the GD step scale is independent of clip length.
            curvature = torch.nn.functional.mse_loss(
                system.laplacian @ points.view(-1, 3),
                system.curvature,
                reduction="sum",
            ) * (curvature_weight / vertices[0].numel())
            (gradient,) = torch.autograd.grad(penetration + curvature, points)
            # x = M^-1 u with symmetric M, so dE/du uses the same Cholesky factorization.
            u.add_(system.solve(gradient.view(-1, 3)), alpha=-mesh_space_lr)

    proxy = system.solve(u).view_as(vertices)
    return proxy, penetration.detach() / len(vertices), curvature.detach() / len(vertices)
