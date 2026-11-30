import json
import multiprocessing as mp
import time
from collections import deque

# ---------------------------------------------------------------------------
# 1. Polyomino Generation & Canonicalization
# ---------------------------------------------------------------------------

def normalize_coords(coords):
    min_r = min(r for r, _ in coords)
    min_c = min(c for _, c in coords)
    return tuple(sorted((r - min_r, c - min_c) for r, c in coords))

def dihedral_transforms(coords):
    """Yield all 8 dihedral transformations (rotations + reflections) of a shape."""
    pts = list(coords)
    for _ in range(4):
        yield normalize_coords(pts)
        yield normalize_coords([(r, -c) for r, c in pts])
        pts = [(c, -r) for r, c in pts]

def canonical_free_shape(coords):
    return min(dihedral_transforms(coords))

def has_hole(coords):
    """Check if a polyomino encloses an interior hole (cannot tile a solid grid)."""
    cell_set = set(coords)
    max_r = max(r for r, _ in coords) + 1
    max_c = max(c for _, c in coords) + 1
    visited = set()
    q = deque([(-1, -1)])
    visited.add((-1, -1))
    while q:
        r, c = q.popleft()
        for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nr, nc = r + dr, c + dc
            if -1 <= nr <= max_r and -1 <= nc <= max_c:
                if (nr, nc) not in cell_set and (nr, nc) not in visited:
                    visited.add((nr, nc))
                    q.append((nr, nc))
    total_bounding = (max_r + 2) * (max_c + 2)
    return len(visited) + len(cell_set) < total_bounding

def generate_free_polyominoes(n):
    """Generate all hole-free canonical free n-ominoes."""
    shapes = {((0, 0),)}
    for _ in range(1, n):
        next_shapes = set()
        for shape in shapes:
            s_set = set(shape)
            for r, c in shape:
                for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    nxt = (r + dr, c + dc)
                    if nxt not in s_set:
                        next_shapes.add(canonical_free_shape(shape + (nxt,)))
        shapes = next_shapes
    return sorted(s for s in shapes if not has_hole(s))

# ---------------------------------------------------------------------------
# 2. Board Placement & Canonical Tiling Symmetry Reduction
# ---------------------------------------------------------------------------

def build_placements(n, shapes):
    """
    Build all legal placements on an n x n grid.
    Returns:
      cell_placements: list of length n*n, where cell_placements[sq] is a list of
                       (piece_id, placement_mask, cells_tuple) covering sq.
    """
    cell_placements = [[] for _ in range(n * n)]
    for pid, shape in enumerate(shapes):
        unique_orientations = set(dihedral_transforms(shape))
        for orient in unique_orientations:
            max_r = max(r for r, _ in orient)
            max_c = max(c for _, c in orient)
            for r0 in range(n - max_r):
                for c0 in range(n - max_c):
                    mask = 0
                    cells = []
                    for dr, dc in orient:
                        sq = (r0 + dr) * n + (c0 + dc)
                        mask |= (1 << sq)
                        cells.append(sq)
                    cells_t = tuple(cells)
                    for sq in cells_t:
                        cell_placements[sq].append((pid, mask, cells_t))
    return cell_placements

def canonical_board_key(n, placement_list):
    """
    Compute a canonical tuple of piece IDs across all 8 symmetries of the n x n board
    so rotated/reflected tilings collapse to a single unique tiling.
    """
    grid = [0] * (n * n)
    for pid, _, cells in placement_list:
        for sq in cells:
            grid[sq] = pid

    best = None
    # 8 dihedral index mappings for an n x n grid
    for rot in range(4):
        for flip in (False, True):
            transformed = []
            for r in range(n):
                for c in range(n):
                    rr, cc = r, c
                    for _ in range(rot):
                        rr, cc = cc, n - 1 - rr
                    if flip:
                        cc = n - 1 - cc
                    transformed.append(grid[rr * n + cc])
            t_tup = tuple(transformed)
            if best is None or t_tup < best:
                best = t_tup
    return best

# ---------------------------------------------------------------------------
# 3. Multiprocess Bitmask Algorithm X Worker
# ---------------------------------------------------------------------------

_G_N = 0
_G_FULL_MASK = 0
_G_CELL_PLACEMENTS = None

def _init_worker(n, cell_placements):
    global _G_N, _G_FULL_MASK, _G_CELL_PLACEMENTS
    _G_N = n
    _G_FULL_MASK = (1 << (n * n)) - 1
    _G_CELL_PLACEMENTS = cell_placements

def _solve_branch(root_placement):
    """Explore all completions given the root placement covering cell 0."""
    n = _G_N
    full_mask = _G_FULL_MASK
    cell_placements = _G_CELL_PLACEMENTS

    pid0, mask0, _ = root_placement
    used_pieces = 1 << pid0
    board_mask = mask0
    current = [root_placement]
    unique_tilings = {}

    def backtrack(b_mask, u_pieces):
        if b_mask == full_mask:
            key = canonical_board_key(n, current)
            if key not in unique_tilings:
                unique_tilings[key] = tuple(sorted(p[0] for p in current))
            return

        # MRV: find the uncovered square with the fewest valid placements
        rem = full_mask ^ b_mask
        best_sq = -1
        best_opts = None
        best_len = 10**9

        temp = rem
        while temp:
            lsb = temp & -temp
            sq = lsb.bit_length() - 1
            temp ^= lsb

            opts = [
                p for p in cell_placements[sq]
                if not (u_pieces & (1 << p[0])) and not (b_mask & p[1])
            ]
            c_len = len(opts)
            if c_len == 0:
                return
            if c_len < best_len:
                best_len = c_len
                best_sq = sq
                best_opts = opts
                if c_len == 1:
                    break

        for p in best_opts:
            current.append(p)
            backtrack(b_mask | p[1], u_pieces | (1 << p[0]))
            current.pop()

    backtrack(board_mask, used_pieces)
    return unique_tilings

# ---------------------------------------------------------------------------
# 4. Orchestrator & Export
# ---------------------------------------------------------------------------

def enumerate_order(n, workers=None):
    t0 = time.perf_counter()
    shapes = generate_free_polyominoes(n)
    cell_placements = build_placements(n, shapes)

    # Every valid tiling covers cell 0; use those placements as root tasks
    root_tasks = cell_placements[0]

    all_tilings = {}
    with mp.Pool(processes=workers, initializer=_init_worker, initargs=(n, cell_placements)) as pool:
        for branch_result in pool.imap_unordered(_solve_branch, root_tasks, chunksize=1):
            all_tilings.update(branch_result)

    unique_subsets = sorted({subset for subset in all_tilings.values()})
    elapsed = time.perf_counter() - t0

    print(
        f"n={n} ({n}x{n}): {len(shapes)} hole-free pieces | "
        f"{len(all_tilings):,} unique tilings | "
        f"{len(unique_subsets):,} solvable {n}-piece subsets | "
        f"{elapsed:.2f}s"
    )

    return {
        "order": n,
        "board_size": [n, n],
        "hole_free_piece_count": len(shapes),
        "pieces": {str(i): [list(pt) for pt in s] for i, s in enumerate(shapes)},
        "unique_tiling_count": len(all_tilings),
        "solvable_subset_count": len(unique_subsets),
        "solvable_subsets": [list(s) for s in unique_subsets],
        # Uncomment below if you also want every board layout saved (large file for n=7):
        # "tilings": [list(k) for k in all_tilings.keys()],
    }

if __name__ == "__main__":
    for order in (4, 5, 6, 7):
        data = enumerate_order(order)
        with open(f"polyomino_{order}x{order}_tilings.json", "w") as f:
            json.dump(data, f, indent=2)