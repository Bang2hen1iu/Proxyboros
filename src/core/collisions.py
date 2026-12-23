# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# Copyright (c) 2026 Bangzhen Liu

"""BVH self-intersection detection and T-pose component whitelist helpers."""

from __future__ import annotations

import torch


def _bvh_class():
    from mesh_intersection.bvh_search_tree import BVH

    return BVH


@torch.no_grad()
def collision_pairs(vertices: torch.Tensor, faces: torch.Tensor, search_tree) -> torch.Tensor:
    """Detect valid self-intersecting face pairs for a single mesh [V, 3]."""
    faces = faces.to(device=vertices.device, dtype=torch.long)
    triangles = vertices[faces]
    pairs = search_tree(triangles.unsqueeze(0)).squeeze(0)
    return pairs[(pairs >= 0).all(dim=1), :].to(dtype=torch.long)


@torch.no_grad()
def batched_collision_pairs(
    vertices: torch.Tensor,
    faces: torch.Tensor,
    search_tree,
) -> torch.Tensor:
    """Detect self-intersecting face pairs for a sequence [T, V, 3] with -1 padding."""
    faces = faces.to(device=vertices.device, dtype=torch.long)
    return search_tree(vertices[:, faces].contiguous()).to(dtype=torch.long)


def canonical_pair_ids(pairs: torch.Tensor, face_count: int) -> torch.Tensor:
    first = torch.minimum(pairs[..., 0], pairs[..., 1])
    second = torch.maximum(pairs[..., 0], pairs[..., 1])
    return first.to(dtype=torch.long) * int(face_count) + second.to(dtype=torch.long)


def valid_collision_mask(
    pairs: torch.Tensor,
    face_count: int,
    ignored_pair_ids: torch.Tensor | None = None,
) -> torch.Tensor:
    """Fixed-size mask of valid collision slots, excluding optional whitelisted pair IDs."""
    valid = (pairs >= 0).all(dim=-1)
    if ignored_pair_ids is not None and ignored_pair_ids.numel() > 0:
        ignored = torch.sort(ignored_pair_ids.to(device=pairs.device, dtype=torch.long)).values
        ids = canonical_pair_ids(pairs, face_count)
        positions = torch.searchsorted(ignored, ids)
        found = (positions < ignored.numel()) & (
            ignored[positions.clamp_max(ignored.numel() - 1)] == ids
        )
        valid = valid & ~found
    return valid


def filter_ignored_pairs(
    pairs: torch.Tensor,
    ignored_pair_ids: torch.Tensor | None,
    face_count: int,
) -> torch.Tensor:
    if pairs.numel() == 0:
        return pairs
    pair_ids = canonical_pair_ids(pairs.to(dtype=torch.long), face_count)
    ignored = torch.zeros(pairs.shape[0], dtype=torch.bool, device=pairs.device)
    if ignored_pair_ids is not None and ignored_pair_ids.numel() > 0:
        sorted_ids = torch.sort(
            torch.unique(ignored_pair_ids.to(device=pairs.device, dtype=torch.long))
        ).values
        positions = torch.searchsorted(sorted_ids, pair_ids)
        valid_positions = positions < sorted_ids.numel()
        safe_positions = positions.clamp(max=max(int(sorted_ids.numel()) - 1, 0))
        ignored = ignored | (valid_positions & (sorted_ids[safe_positions] == pair_ids))
    return pairs[~ignored]


def face_connected_components(faces: torch.Tensor) -> torch.Tensor:
    if faces.ndim != 2 or faces.shape[-1] != 3:
        raise ValueError("faces must have shape [F, 3].")

    face_count = int(faces.shape[0])
    if face_count == 0:
        return torch.empty(0, dtype=torch.long, device=faces.device)

    parent = list(range(face_count))
    rank = [0] * face_count

    def find(face_id: int) -> int:
        while parent[face_id] != face_id:
            parent[face_id] = parent[parent[face_id]]
            face_id = parent[face_id]
        return face_id

    def union(left: int, right: int) -> None:
        left_root = find(left)
        right_root = find(right)
        if left_root == right_root:
            return
        if rank[left_root] < rank[right_root]:
            parent[left_root] = right_root
        elif rank[left_root] > rank[right_root]:
            parent[right_root] = left_root
        else:
            parent[right_root] = left_root
            rank[left_root] += 1

    edge_owner: dict[tuple[int, int], int] = {}
    for face_id, face in enumerate(faces.to(dtype=torch.long).detach().cpu().tolist()):
        a, b, c = int(face[0]), int(face[1]), int(face[2])
        for start, end in ((a, b), (b, c), (c, a)):
            if start == end:
                continue
            edge = (start, end) if start < end else (end, start)
            owner = edge_owner.get(edge)
            if owner is None:
                edge_owner[edge] = face_id
            else:
                union(face_id, owner)

    root_to_component: dict[int, int] = {}
    component_ids = []
    for face_id in range(face_count):
        root = find(face_id)
        component_id = root_to_component.setdefault(root, len(root_to_component))
        component_ids.append(component_id)
    return torch.tensor(component_ids, dtype=torch.long, device=faces.device)


def face_adjacency(faces: torch.Tensor) -> list[list[int]]:
    if faces.ndim != 2 or faces.shape[-1] != 3:
        raise ValueError("faces must have shape [F, 3].")

    neighbors = [set() for _ in range(int(faces.shape[0]))]
    edge_faces: dict[tuple[int, int], list[int]] = {}
    for face_id, face in enumerate(faces.to(dtype=torch.long).detach().cpu().tolist()):
        a, b, c = int(face[0]), int(face[1]), int(face[2])
        for start, end in ((a, b), (b, c), (c, a)):
            if start == end:
                continue
            edge = (start, end) if start < end else (end, start)
            owners = edge_faces.setdefault(edge, [])
            for owner in owners:
                neighbors[face_id].add(owner)
                neighbors[owner].add(face_id)
            owners.append(face_id)
    return [sorted(face_neighbors) for face_neighbors in neighbors]


def face_ring_neighbors(adjacency: list[list[int]], face_id: int, ring: int) -> list[int]:
    if ring < 0:
        raise ValueError("ring must be non-negative.")
    if face_id < 0 or face_id >= len(adjacency):
        raise ValueError("face_id is out of range.")

    visited = {int(face_id)}
    frontier = {int(face_id)}
    for _ in range(int(ring)):
        next_frontier = set()
        for face in frontier:
            next_frontier.update(adjacency[face])
        next_frontier.difference_update(visited)
        visited.update(next_frontier)
        frontier = next_frontier
        if not frontier:
            break
    return sorted(visited)


def split_collision_pairs_by_component(
    pairs: torch.Tensor,
    faces: torch.Tensor,
    face_component_ids: torch.Tensor | None = None,
) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    if pairs.ndim != 2 or pairs.shape[-1] != 2:
        raise ValueError("pairs must have shape [P, 2].")

    faces = faces.to(dtype=torch.long)
    if face_component_ids is None:
        face_component_ids = face_connected_components(faces)
    face_component_ids = face_component_ids.to(device=faces.device, dtype=torch.long)

    empty = torch.empty(0, 2, dtype=torch.long, device=pairs.device)
    if pairs.numel() == 0:
        return empty, empty, face_component_ids

    pairs = pairs.to(dtype=torch.long)
    components = face_component_ids.to(device=pairs.device)
    same_mask = components[pairs[:, 0]] == components[pairs[:, 1]]
    return pairs[same_mask], pairs[~same_mask], face_component_ids


def collision_ignore_pair_ids_from_pairs(
    pairs: torch.Tensor,
    faces: torch.Tensor,
    ring: int = 0,
) -> torch.Tensor:
    """Return topology-dilated cross-component T-pose assembly ignore pair IDs."""
    if pairs.ndim != 2 or pairs.shape[-1] != 2:
        raise ValueError("pairs must have shape [P, 2].")
    if ring < 0:
        raise ValueError("ring must be non-negative.")

    faces = faces.to(device=pairs.device, dtype=torch.long)
    if pairs.numel() == 0:
        return torch.empty(0, dtype=torch.long, device=pairs.device)

    _, cross_pairs, face_component_ids = split_collision_pairs_by_component(pairs, faces)
    if cross_pairs.numel() == 0:
        return torch.empty(0, dtype=torch.long, device=pairs.device)

    adjacency = face_adjacency(faces)
    face_components = [int(value) for value in face_component_ids.detach().cpu().tolist()]
    face_count = int(faces.shape[0])
    neighborhoods: dict[int, list[int]] = {}
    ignored_pair_ids: set[int] = set()
    for first, second in cross_pairs.detach().cpu().tolist():
        first = int(first)
        second = int(second)
        first_neighbors = neighborhoods.setdefault(
            first, face_ring_neighbors(adjacency, first, int(ring))
        )
        second_neighbors = neighborhoods.setdefault(
            second, face_ring_neighbors(adjacency, second, int(ring))
        )
        for first_neighbor in first_neighbors:
            for second_neighbor in second_neighbors:
                if face_components[first_neighbor] == face_components[second_neighbor]:
                    continue
                low = min(int(first_neighbor), int(second_neighbor))
                high = max(int(first_neighbor), int(second_neighbor))
                ignored_pair_ids.add(low * face_count + high)

    if not ignored_pair_ids:
        return torch.empty(0, dtype=torch.long, device=pairs.device)
    return torch.tensor(sorted(ignored_pair_ids), dtype=torch.long, device=pairs.device)


@torch.no_grad()
def collision_pairs_by_frame(
    vertices: torch.Tensor,
    faces: torch.Tensor,
    search_tree,
    ignored_pair_ids: torch.Tensor | None = None,
) -> list[torch.Tensor]:
    faces = faces.to(device=vertices.device, dtype=torch.long)
    pairs = batched_collision_pairs(vertices, faces, search_tree)
    valid = valid_collision_mask(pairs, int(faces.shape[0]), ignored_pair_ids)
    return [frame_pairs[frame_valid] for frame_pairs, frame_valid in zip(pairs, valid)]


class CollisionContext:
    def __init__(
        self,
        max_collisions: int = 8,
        ignored_pair_ids: torch.Tensor | None = None,
    ):
        self.max_collisions = int(max_collisions)
        self._search_tree = None
        self.ignored_pair_ids = None
        self.set_ignored_pair_ids(ignored_pair_ids)

    def set_ignored_pair_ids(self, ignored_pair_ids: torch.Tensor | None) -> None:
        if ignored_pair_ids is not None and ignored_pair_ids.numel() > 0:
            ignored_pair_ids = torch.sort(
                torch.unique(ignored_pair_ids.to(dtype=torch.long))
            ).values
        self.ignored_pair_ids = ignored_pair_ids

    def _get_search_tree(self):
        if self._search_tree is None:
            self._search_tree = _bvh_class()(max_collisions=self.max_collisions)
        return self._search_tree

    @torch.no_grad()
    def pairs(self, vertices: torch.Tensor, faces: torch.Tensor) -> torch.Tensor:
        faces = faces.to(device=vertices.device, dtype=torch.long)
        pairs = collision_pairs(vertices, faces, self._get_search_tree())
        return filter_ignored_pairs(pairs, self.ignored_pair_ids, int(faces.shape[0]))

    @torch.no_grad()
    def pairs_by_frame(self, vertices: torch.Tensor, faces: torch.Tensor) -> list[torch.Tensor]:
        return collision_pairs_by_frame(
            vertices,
            faces,
            self._get_search_tree(),
            self.ignored_pair_ids,
        )

    @torch.no_grad()
    def pair_ids(self, vertices: torch.Tensor, faces: torch.Tensor) -> torch.Tensor:
        faces = faces.to(device=vertices.device, dtype=torch.long)
        pairs = self.pairs(vertices, faces)
        if pairs.numel() == 0:
            return torch.empty(0, dtype=torch.long, device=vertices.device)
        pair_ids = canonical_pair_ids(pairs.to(dtype=torch.long), int(faces.shape[0]))
        return torch.sort(torch.unique(pair_ids)).values

    @torch.no_grad()
    def pair_ids_by_frame(self, vertices: torch.Tensor, faces: torch.Tensor) -> torch.Tensor:
        faces = faces.to(device=vertices.device, dtype=torch.long)
        pair_ids = []
        for pairs in self.pairs_by_frame(vertices, faces):
            if pairs.numel() > 0:
                pair_ids.append(canonical_pair_ids(pairs.to(dtype=torch.long), int(faces.shape[0])))
        if not pair_ids:
            return torch.empty(0, dtype=torch.long, device=vertices.device)
        return torch.sort(torch.unique(torch.cat(pair_ids, dim=0))).values

    @torch.no_grad()
    def count_by_frame(self, vertices: torch.Tensor, faces: torch.Tensor) -> tuple[list[int], int]:
        pairs = batched_collision_pairs(vertices, faces, self._get_search_tree())
        valid = valid_collision_mask(pairs, int(faces.shape[0]), self.ignored_pair_ids)
        per_frame = valid.sum(dim=-1).cpu().tolist()
        return per_frame, sum(per_frame)
