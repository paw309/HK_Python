#!/usr/bin/env python3
"""
Standalone solver to verify how many tilings (and piece subsets) in
pentomino_tilings.json (5x5) and hexomino_tilings.json (6x6) can be
completed by a non-revisiting piece path under the logic.ts cluster rules.
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

Coord = Tuple[int, int]
PieceMap = Dict[str, List[Coord]]

ORTHO_NEIGHBORS: Tuple[Coord, ...] = ((1, 0), (-1, 0), (0, 1), (0, -1))

KNIGHT_VECTORS: Tuple[Coord, ...] = (
    (-2, -1), (-2, 1), (-1, -2), (-1, 2),
    (1, -2), (1, 2), (2, -1), (2, 1),
)


@dataclass(frozen=True)
class TilingBoard:
    """One board tiling: a list of k-cell tiles covering every board cell once."""
    index: int
    subset_index: Optional[int]
    piece_ids: Tuple[str, ...]
    tiles: Tuple[FrozenSet[Coord], ...]
    tile_canonical_keys: Tuple[str, ...]


# ─── Symmetry & Canonical Keys (mirrors logic.ts) ────────────────────────────

def normalize_cells(cells: Iterable[Coord]) -> Tuple[Coord, ...]:
    pts = list(cells)
    min_r = min(r for r, _ in pts)
    min_c = min(c for _, c in pts)
    return tuple(sorted((r - min_r, c - min_c) for r, c in pts))


def all_orientations(cells: Iterable[Coord]) -> List[Tuple[Coord, ...]]:
    """All 8 dihedral symmetries (4 rotations x 2 reflections), normalized."""
    base = list(cells)
    transforms = [
        lambda r, c: (r, c),
        lambda r, c: (c, -r),
        lambda r, c: (-r, -c),
        lambda r, c: (-c, r),
        lambda r, c: (r, -c),
        lambda r, c: (-r, c),
        lambda r, c: (c, r),
        lambda r, c: (-c, -r),
    ]
    seen: Set[Tuple[Coord, ...]] = set()
    out: List[Tuple[Coord, ...]] = []
    for fn in transforms:
        norm = normalize_cells(fn(r, c) for r, c in base)
        if norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def canonical_key(cells: Iterable[Coord]) -> str:
    """Orientation-independent key (lexicographically smallest of 8 symmetries)."""
    best: Optional[str] = None
    for orient in all_orientations(cells):
        key = "|".join(f"{r},{c}" for r, c in sorted(orient))
        if best is None or key < best:
            best = key
    assert best is not None
    return best


def is_sub_shape(cluster: Sequence[Coord], target: Sequence[Coord]) -> bool:
    """True if some translation of `cluster` fits inside some orientation of `target`."""
    if len(cluster) > len(target):
        return False
    c_norm = normalize_cells(cluster)
    c_rows = max(r for r, _ in c_norm)
    c_cols = max(c for _, c in c_norm)

    for orient in all_orientations(target):
        o_set = set(orient)
        o_rows = max(r for r, _ in orient)
        o_cols = max(c for _, c in orient)
        for dr in range(o_rows - c_rows + 1):
            for dc in range(o_cols - c_cols + 1):
                if all((r + dr, c + dc) in o_set for r, c in c_norm):
                    return True
    return False


# ─── Cluster & Locking Logic (mirrors logic.ts) ──────────────────────────────

def find_clusters(cells: Iterable[Coord]) -> List[List[Coord]]:
    """Orthogonally connected components of the given cells."""
    remaining: Set[Coord] = set(cells)
    clusters: List[List[Coord]] = []
    for start in cells:
        if start not in remaining:
            continue
        remaining.remove(start)
        cluster: List[Coord] = []
        stack = [start]
        while stack:
            r, c = stack.pop()
            cluster.append((r, c))
            for dr, dc in ORTHO_NEIGHBORS:
                nxt = (r + dr, c + dc)
                if nxt in remaining:
                    remaining.remove(nxt)
                    stack.append(nxt)
        clusters.append(cluster)
    return clusters


def classify_cluster_free(
    cluster: Sequence[Coord],
    k: int,
    unbuilt_keys: Set[str],
    unbuilt_shapes: Sequence[Sequence[Coord]],
) -> str:
    """
    Free-placement cluster classification:
      - 'lock'  : size == k and canonical key matches an unbuilt target
      - 'alive' : size < k and fits inside at least one unbuilt target
      - 'dead'  : otherwise
    """
    if len(cluster) > k:
        return "dead"
    if len(cluster) == k:
        return "lock" if canonical_key(cluster) in unbuilt_keys else "dead"
    return "alive" if any(is_sub_shape(cluster, shp) for shp in unbuilt_shapes) else "dead"


def classify_cluster_exact(
    cluster: Sequence[Coord],
    k: int,
    unbuilt_tiles: Sequence[FrozenSet[Coord]],
) -> str:
    """
    Exact-cell tile classification:
      - 'lock'  : exact cell set equals an unbuilt tile
      - 'alive' : size < k and all cells belong to some single unbuilt tile
      - 'dead'  : otherwise
    """
    if len(cluster) > k:
        return "dead"
    c_set = set(cluster)
    if len(cluster) == k:
        return "lock" if any(c_set == tile for tile in unbuilt_tiles) else "dead"
    return "alive" if any(c_set.issubset(tile) for tile in unbuilt_tiles) else "dead"


# ─── Tiling Generation from JSON ─────────────────────────────────────────────

def placements_on_board(cells: Sequence[Coord], rows: int, cols: int) -> List[FrozenSet[Coord]]:
    """All valid translations of all orientations of `cells` on a rows x cols board."""
    out: List[FrozenSet[Coord]] = []
    seen: Set[FrozenSet[Coord]] = set()
    for orient in all_orientations(cells):
        max_r = max(r for r, _ in orient)
        max_c = max(c for _, c in orient)
        for dr in range(rows - max_r):
            for dc in range(cols - max_c):
                placed = frozenset((r + dr, c + dc) for r, c in orient)
                if placed not in seen:
                    seen.add(placed)
                    out.append(placed)
    return out


def generate_tilings_for_subset(
    rows: int,
    cols: int,
    piece_ids: Sequence[str],
    pieces: PieceMap,
    without_replacement: bool = True,
    max_tilings: Optional[int] = None,
) -> List[Tuple[Tuple[str, ...], Tuple[FrozenSet[Coord], ...]]]:
    """
    Find exact tilings of `rows x cols` using the given `piece_ids`.
    Uses deterministic first-uncovered-cell backtracking (Algorithm X style).
    """
    total_cells = rows * cols
    k = len(pieces[piece_ids[0]])
    if len(piece_ids) * k != total_cells:
        return []

    all_cells = [(r, c) for r in range(rows) for c in range(cols)]
    cell_to_idx = {cell: i for i, cell in enumerate(all_cells)}

    # Precompute bitmasks for fast overlap checking
    piece_masks: List[List[Tuple[int, FrozenSet[Coord]]]] = []
    for pid in piece_ids:
        masks_for_pid: List[Tuple[int, FrozenSet[Coord]]] = []
        for placement in placements_on_board(pieces[pid], rows, cols):
            mask = 0
            for cell in placement:
                mask |= 1 << cell_to_idx[cell]
            masks_for_pid.append((mask, placement))
        piece_masks.append(masks_for_pid)

    used_piece = [False] * len(piece_ids)
    chosen_ids: List[str] = []
    chosen_tiles: List[FrozenSet[Coord]] = []
    results: List[Tuple[Tuple[str, ...], Tuple[FrozenSet[Coord], ...]]] = []
    full_mask = (1 << total_cells) - 1

    def backtrack(occupied_mask: int) -> None:
        if max_tilings is not None and len(results) >= max_tilings:
            return
        if occupied_mask == full_mask:
            results.append((tuple(chosen_ids), tuple(chosen_tiles)))
            return

        # Pick first uncovered cell
        first_free_idx = 0
        while (occupied_mask >> first_free_idx) & 1:
            first_free_idx += 1
        first_free_bit = 1 << first_free_idx

        for p_idx, pid in enumerate(piece_ids):
            if without_replacement and used_piece[p_idx]:
                continue
            for p_mask, placement in piece_masks[p_idx]:
                if (p_mask & first_free_bit) and (occupied_mask & p_mask) == 0:
                    if without_replacement:
                        used_piece[p_idx] = True
                    chosen_ids.append(pid)
                    chosen_tiles.append(placement)

                    backtrack(occupied_mask | p_mask)

                    chosen_tiles.pop()
                    chosen_ids.pop()
                    if without_replacement:
                        used_piece[p_idx] = False

                    if max_tilings is not None and len(results) >= max_tilings:
                        return

    backtrack(0)
    return results


def load_tilings_from_json(json_path: Path, max_tilings_per_subset: Optional[int] = None) -> Tuple[int, int, int, List[TilingBoard]]:
    data = json.loads(json_path.read_text(encoding="utf-8"))
    order = int(data["order"])
    board_rows, board_cols = int(data["board_size"][0]), int(data["board_size"][1])
    raw_pieces: Dict[str, List[List[int]]] = data["pieces"]
    pieces: PieceMap = {
        str(k): [(int(r), int(c)) for r, c in coords]
        for k, coords in raw_pieces.items()
    }

    subsets: Optional[List[List[int]]] = data.get("solvable_subsets")
    boards: List[TilingBoard] = []

    if subsets:
        for sub_idx, sub in enumerate(subsets):
            pids = [str(x) for x in sub]
            found = generate_tilings_for_subset(
                board_rows,
                board_cols,
                pids,
                pieces,
                without_replacement=True,
                max_tilings=max_tilings_per_subset,
            )
            for used_ids, tiles in found:
                canon_keys = tuple(canonical_key(t) for t in tiles)
                boards.append(
                    TilingBoard(
                        index=len(boards),
                        subset_index=sub_idx,
                        piece_ids=used_ids,
                        tiles=tiles,
                        tile_canonical_keys=canon_keys,
                    )
                )
    else:
        # Fallback if a JSON provides subsets of size (rows*cols)//order
        n_needed = (board_rows * board_cols) // order
        from itertools import combinations
        for sub_idx, comb in enumerate(combinations(sorted(pieces.keys(), key=lambda x: int(x) if x.isdigit() else x), n_needed)):
            found = generate_tilings_for_subset(
                board_rows,
                board_cols,
                comb,
                pieces,
                without_replacement=True,
                max_tilings=max_tilings_per_subset,
            )
            for used_ids, tiles in found:
                canon_keys = tuple(canonical_key(t) for t in tiles)
                boards.append(
                    TilingBoard(
                        index=len(boards),
                        subset_index=sub_idx,
                        piece_ids=used_ids,
                        tiles=tiles,
                        tile_canonical_keys=canon_keys,
                    )
                )

    return order, board_rows, board_cols, boards


# ─── Piece Path Simulation & Solver ──────────────────────────────────────────

def piece_moves_from(
    pos: Coord,
    rows: int,
    cols: int,
    visited: Set[Coord],
    vectors: Sequence[Coord],
) -> List[Coord]:
    r, c = pos
    moves: List[Coord] = []
    for dr, dc in vectors:
        nr, nc = r + dr, c + dc
        if 0 <= nr < rows and 0 <= nc < cols and (nr, nc) not in visited:
            moves.append((nr, nc))
    return moves


def can_complete_tiling(
    board: TilingBoard,
    rows: int,
    cols: int,
    k: int,
    vectors: Sequence[Coord],
    match_mode: str = "exact",
    start_cells: Optional[Sequence[Coord]] = None,
    node_limit: int = 250_000,
) -> bool:
    """
    Returns True if a non-revisiting path of length rows*cols exists using
    `vectors` that locks every tile in `board` without producing a 'dead'
    cluster or running out of room.
    """
    total_cells = rows * cols
    num_tiles = len(board.tiles)

    if start_cells is None:
        starts = [(r, c) for r in range(rows) for c in range(cols)]
    else:
        starts = list(start_cells)

    # Precompute canonical shapes for 'free' mode
    all_tile_shapes = [tuple(t) for t in board.tiles]

    nodes = 0

    def step(
        path: List[Coord],
        visited: Set[Coord],
        locked_cells: Set[Coord],
        locked_count: int,
        built_mask: int,
    ) -> bool:
        nonlocal nodes
        if nodes >= node_limit:
            return False
        nodes += 1

        if locked_count == num_tiles and len(path) == total_cells:
            return True

        open_cells = [cell for cell in path if cell not in locked_cells]
        clusters = find_clusters(open_cells)

        unbuilt_tiles = [board.tiles[i] for i in range(num_tiles) if not ((built_mask >> i) & 1)]
        unbuilt_keys = {board.tile_canonical_keys[i] for i in range(num_tiles) if not ((built_mask >> i) & 1)}
        unbuilt_shapes = [all_tile_shapes[i] for i in range(num_tiles) if not ((built_mask >> i) & 1)]

        live_capacity = 0
        new_locked_cells: Set[Coord] = set()
        newly_locked_indices: List[int] = []

        for cl in clusters:
            if match_mode == "exact":
                status = classify_cluster_exact(cl, k, unbuilt_tiles)
                if status == "dead":
                    return False
                if status == "alive":
                    live_capacity += len(cl)
                elif status == "lock":
                    cl_set = frozenset(cl)
                    for idx, tile in enumerate(board.tiles):
                        if not ((built_mask >> idx) & 1) and tile == cl_set:
                            newly_locked_indices.append(idx)
                            new_locked_cells.update(cl)
                            break
            else:
                status = classify_cluster_free(cl, k, unbuilt_keys, unbuilt_shapes)
                if status == "dead":
                    return False
                if status == "alive":
                    live_capacity += len(cl)
                elif status == "lock":
                    ckey = canonical_key(cl)
                    for idx, tkey in enumerate(board.tile_canonical_keys):
                        if not ((built_mask >> idx) & 1) and tkey == ckey:
                            newly_locked_indices.append(idx)
                            new_locked_cells.update(cl)
                            break

        next_locked_cells = locked_cells | new_locked_cells
        next_locked_count = locked_count + len(newly_locked_indices)
        next_built_mask = built_mask
        for idx in newly_locked_indices:
            next_built_mask |= 1 << idx

        if next_locked_count == num_tiles and len(path) == total_cells:
            return True

        # Room check (mirrors isOutOfRoom in tektomino/index.ts)
        needed = k * (num_tiles - next_locked_count)
        unvisited_count = total_cells - len(visited)
        if needed > 0 and (unvisited_count + live_capacity) < needed:
            return False

        # Order next moves by Warnsdorff heuristic (fewest onward moves first)
        current = path[-1]
        candidates = piece_moves_from(current, rows, cols, visited, vectors)
        if not candidates:
            return False

        candidates.sort(
            key=lambda m: len(
                piece_moves_from(m, rows, cols, visited | {m}, vectors)
            )
        )

        for nxt in candidates:
            visited.add(nxt)
            path.append(nxt)
            if step(path, visited, next_locked_cells, next_locked_count, next_built_mask):
                return True
            path.pop()
            visited.remove(nxt)

        return False

    for s in starts:
        nodes = 0
        if step([s], {s}, set(), 0, 0):
            return True
    return False


# ─── Multiprocessing Worker ──────────────────────────────────────────────────

_WORKER_ARGS: Tuple[int, int, int, Tuple[Coord, ...], str, int] = (5, 5, 5, KNIGHT_VECTORS, "exact", 250_000)


def _init_worker(rows: int, cols: int, k: int, vectors: Tuple[Coord, ...], match_mode: str, node_limit: int) -> None:
    global _WORKER_ARGS
    _WORKER_ARGS = (rows, cols, k, vectors, match_mode, node_limit)


def _check_board_worker(board: TilingBoard) -> Tuple[int, Optional[int], bool]:
    rows, cols, k, vectors, match_mode, node_limit = _WORKER_ARGS
    ok = can_complete_tiling(
        board=board,
        rows=rows,
        cols=cols,
        k=k,
        vectors=vectors,
        match_mode=match_mode,
        node_limit=node_limit,
    )
    return board.index, board.subset_index, ok


def evaluate_dataset(
    label: str,
    json_path: Path,
    vectors: Sequence[Coord] = KNIGHT_VECTORS,
    match_mode: str = "exact",
    max_tilings_per_subset: Optional[int] = None,
    node_limit: int = 250_000,
    workers: Optional[int] = None,
) -> None:
    t0 = time.perf_counter()
    if not json_path.exists():
        print(f"[{label}] Missing file: {json_path}")
        return

    k, rows, cols, boards = load_tilings_from_json(json_path, max_tilings_per_subset=max_tilings_per_subset)
    n_workers = workers or max(1, (mp.cpu_count() or 1) - 1)

    solvable_board_indices: List[int] = []
    solvable_subsets: Set[int] = set()
    all_subsets: Set[int] = {b.subset_index for b in boards if b.subset_index is not None}

    with mp.Pool(
        processes=n_workers,
        initializer=_init_worker,
        initargs=(rows, cols, k, tuple(vectors), match_mode, node_limit),
    ) as pool:
        for b_idx, sub_idx, ok in pool.imap_unordered(_check_board_worker, boards, chunksize=8):
            if ok:
                solvable_board_indices.append(b_idx)
                if sub_idx is not None:
                    solvable_subsets.add(sub_idx)

    elapsed = time.perf_counter() - t0
    print(f"=== {label} ({rows}x{cols}, order={k}, mode={match_mode}) ===")
    print(f"Generated tilings tested : {len(boards)}")
    print(f"Solvable tilings         : {len(solvable_board_indices)}")
    if all_subsets:
        print(f"Solvable subsets         : {len(solvable_subsets)} / {len(all_subsets)}")
    print(f"Elapsed time             : {elapsed:.2f}s\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify piece solvability on polyomino tiling JSON datasets.")
    parser.add_argument("--pentomino-json", type=Path, default=Path("pentomino_tilings.json"))
    parser.add_argument("--hexomino-json", type=Path, default=Path("hexomino_tilings.json"))
    parser.add_argument("--match-mode", choices=("exact", "free"), default="exact",
                        help="'exact' matches tile coordinates; 'free' matches any rotation/reflection of a tile's shape.")
    parser.add_argument("--max-per-subset", type=int, default=None,
                        help="Optional cap on generated tilings per subset (useful for quick smoke tests on 6x6).")
    parser.add_argument("--node-limit", type=int, default=250_000,
                        help="Max search nodes per starting cell before giving up on a tiling.")
    parser.add_argument("--workers", type=int, default=None)
    args = parser.parse_args()

    evaluate_dataset(
        label="5x5 Pentominoes",
        json_path=args.pentomino_json,
        vectors=KNIGHT_VECTORS,
        match_mode=args.match_mode,
        max_tilings_per_subset=args.max_per_subset,
        node_limit=args.node_limit,
        workers=args.workers,
    )
    evaluate_dataset(
        label="6x6 Hexominoes",
        json_path=args.hexomino_json,
        vectors=KNIGHT_VECTORS,
        match_mode=args.match_mode,
        max_tilings_per_subset=args.max_per_subset,
        node_limit=args.node_limit,
        workers=args.workers,
    )


if __name__ == "__main__":
    main()