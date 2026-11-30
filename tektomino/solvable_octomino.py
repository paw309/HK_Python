import base64
import random
import re
import time
import zlib
from collections import deque

# ---------------------------------------------------------------------------
# 1. Octomino Generation (363 Hole-Free Free Octominoes)
# ---------------------------------------------------------------------------

def normalize_coords(coords):
    min_r = min(r for r, _ in coords)
    min_c = min(c for _, c in coords)
    return tuple(sorted((r - min_r, c - min_c) for r, c in coords))

def dihedral_transforms(coords):
    pts = list(coords)
    for _ in range(4):
        yield normalize_coords(pts)
        yield normalize_coords([(r, -c) for r, c in pts])
        pts = [(c, -r) for r, c in pts]

def canonical_free_shape(coords):
    return min(dihedral_transforms(coords))

def has_hole(coords):
    cell_set = set(coords)
    max_r = max(r for r, _ in coords) + 1
    max_c = max(c for _, c in coords) + 1
    visited = {(-1, -1)}
    q = deque([(-1, -1)])
    while q:
        r, c = q.popleft()
        for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nr, nc = r + dr, c + dc
            if -1 <= nr <= max_r and -1 <= nc <= max_c:
                if (nr, nc) not in cell_set and (nr, nc) not in visited:
                    visited.add((nr, nc))
                    q.append((nr, nc))
    return len(visited) + len(cell_set) < (max_r + 2) * (max_c + 2)

def generate_hole_free_octominoes(n=8):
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
# 2. Compact Tiling Codec (Encode / Decode Unique ID)
# ---------------------------------------------------------------------------

def encode_tiling_id(n, solution):
    """
    Pack an 8x8 8-octomino tiling into a self-verifying 40-char Base32 ID:
      - 192 bits: 64 squares x 3-bit normalized piece index (0..7, ordered by first appearance)
      - 8 bits:   CRC-8 checksum over the 24 packed bytes
    """
    # Order pieces deterministically by their minimum occupied square index
    ordered = sorted(solution, key=lambda p: min(p[2]))
    owner = [0] * (n * n)
    for local_idx, (_, _, cells, _) in enumerate(ordered):
        for sq in cells:
            owner[sq] = local_idx

    bit_acc = 0
    for sq in range(n * n):
        bit_acc = (bit_acc << 3) | owner[sq]

    payload = bit_acc.to_bytes(24, "big")
    checksum = zlib.crc32(payload) & 0xFF
    full_bytes = payload + bytes([checksum])  # 25 bytes = 200 bits (exact multiple of 5 for Base32)
    token = base64.b32encode(full_bytes).decode("ascii")
    return f"OCT8-{token}"

def decode_tiling_id(tiling_id, shapes=None):
    """
    Decode an 'OCT8-...' identifier back into canonical piece IDs, board placements,
    and parity deltas so the exact layout can be regenerated.
    """
    n = 8
    clean = tiling_id.strip().upper()
    if clean.startswith("OCT8-"):
        clean = clean[5:]
    if len(clean) != 40:
        raise ValueError(f"Expected 40-character Base32 payload, got {len(clean)}.")

    raw = base64.b32decode(clean)
    payload, checksum = raw[:24], raw[24]
    if (zlib.crc32(payload) & 0xFF) != checksum:
        raise ValueError("Invalid tiling ID: checksum mismatch.")

    bit_acc = int.from_bytes(payload, "big")
    owner = [0] * (n * n)
    for sq in range(n * n - 1, -1, -1):
        owner[sq] = bit_acc & 0b111
        bit_acc >>= 3

    if shapes is None:
        shapes = generate_hole_free_octominoes(n)
    shape_to_pid = {s: i for i, s in enumerate(shapes)}

    groups = {i: [] for i in range(n)}
    for sq, local_idx in enumerate(owner):
        groups[local_idx].append(sq)

    reconstructed = []
    for local_idx in range(n):
        cells = tuple(sorted(groups[local_idx]))
        if len(cells) != n:
            raise ValueError(f"Piece {local_idx} has {len(cells)} cells (expected {n}).")
        coords = tuple((sq // n, sq % n) for sq in cells)
        canon = canonical_free_shape(coords)
        if canon not in shape_to_pid:
            raise ValueError(f"Decoded shape {canon} is not a valid hole-free octomino.")
        pid = shape_to_pid[canon]
        mask = sum(1 << sq for sq in cells)
        light_c = sum(1 for r, c in coords if (r + c) % 2 == 0)
        delta = 2 * light_c - n
        reconstructed.append((pid, mask, cells, delta))

    return shapes, reconstructed

def decode_from_svg(svg_path, shapes=None):
    """Extract the embedded tiling ID from an SVG file and reconstruct the solution."""
    with open(svg_path, "r", encoding="utf-8") as f:
        content = f.read()
    match = re.search(r'OCT8-[A-Z2-7]{40}', content)
    if not match:
        raise ValueError("No OCT8 tiling identifier found in SVG.")
    return match.group(0), decode_tiling_id(match.group(0), shapes=shapes)

# ---------------------------------------------------------------------------
# 3. Placement Precomputation & Single-Solution Bitmask Solver
# ---------------------------------------------------------------------------

def build_placements_with_parity(n, shapes):
    cell_placements = [[] for _ in range(n * n)]
    max_abs_delta = 0
    for pid, shape in enumerate(shapes):
        for orient in set(dihedral_transforms(shape)):
            max_r = max(r for r, _ in orient)
            max_c = max(c for _, c in orient)
            for r0 in range(n - max_r):
                for c0 in range(n - max_c):
                    mask = 0
                    cells = []
                    light_count = 0
                    for dr, dc in orient:
                        rr, cc = r0 + dr, c0 + dc
                        sq = rr * n + cc
                        mask |= (1 << sq)
                        cells.append(sq)
                        if (rr + cc) % 2 == 0:
                            light_count += 1
                    delta = 2 * light_count - n
                    if abs(delta) > max_abs_delta:
                        max_abs_delta = abs(delta)
                    placement = (pid, mask, tuple(cells), delta)
                    for sq in cells:
                        cell_placements[sq].append(placement)
    return cell_placements, max_abs_delta

def solve_single_8x8(seed=None):
    rng = random.Random(seed)
    n = 8
    full_mask = (1 << 64) - 1

    t0 = time.perf_counter()
    shapes = generate_hole_free_octominoes(n)
    cell_placements, max_abs_delta = build_placements_with_parity(n, shapes)

    for sq in range(64):
        rng.shuffle(cell_placements[sq])

    solution = []
    nodes_visited = 0

    def backtrack(b_mask, u_pieces, pieces_placed, cur_delta):
        nonlocal nodes_visited
        nodes_visited += 1

        if b_mask == full_mask:
            return cur_delta == 0

        rem_pieces = n - pieces_placed
        if abs(cur_delta) > rem_pieces * max_abs_delta:
            return False

        rem = full_mask ^ b_mask
        best_opts = None
        best_len = 10**9

        temp = rem
        while temp:
            lsb = temp & -temp
            sq = lsb.bit_length() - 1
            temp ^= lsb

            opts = [
                p for p in cell_placements[sq]
                if not (u_pieces & (1 << p[0]))
                and not (b_mask & p[1])
                and abs(cur_delta + p[3]) <= (rem_pieces - 1) * max_abs_delta
            ]
            c_len = len(opts)
            if c_len == 0:
                return False
            if c_len < best_len:
                best_len = c_len
                best_opts = opts
                if c_len == 1:
                    break

        rng.shuffle(best_opts)
        best_opts.sort(key=lambda p: abs(cur_delta + p[3]))

        for p in best_opts:
            pid, p_mask, cells, delta = p
            solution.append(p)
            if backtrack(b_mask | p_mask, u_pieces | (1 << pid), pieces_placed + 1, cur_delta + delta):
                return True
            solution.pop()

        return False

    if not backtrack(0, 0, 0, 0):
        raise RuntimeError("No solution found.")

    return shapes, solution, time.perf_counter() - t0, nodes_visited

# ---------------------------------------------------------------------------
# 4. SVG Renderer with Embedded Tiling Identifier
# ---------------------------------------------------------------------------

def render_solution_svg(n, shapes, solution, filename="octomino_8x8_solution.svg"):
    palette = [
        "#3b6e8c", "#d97742", "#4c8c64", "#c9a236",
        "#7d5ba6", "#2f9c95", "#c44d58", "#6c7a89",
    ]

    tiling_id = encode_tiling_id(n, solution)

    # Order deterministically by canonical piece ID for consistent coloring & legend
    ordered_sol = sorted(solution, key=lambda p: p[0])

    cell_size = 64
    pad = 24
    footer_h = 34
    legend_width = 250
    board_px = n * cell_size
    width = pad * 2 + board_px + legend_width
    height = pad * 2 + board_px + footer_h

    owner = {}
    for idx, (pid, _, cells, _) in enumerate(ordered_sol):
        for sq in cells:
            owner[sq] = idx

    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" data-tiling-id="{tiling_id}" '
        f'font-family="system-ui, -apple-system, sans-serif">',
        f'  <metadata><tiling-id>{tiling_id}</tiling-id></metadata>',
        f'  <rect width="100%" height="100%" fill="#faf8f5"/>',
    ]

    for r in range(n):
        for c in range(n):
            sq = r * n + c
            idx = owner[sq]
            x = pad + c * cell_size
            y = pad + r * cell_size
            svg.append(
                f'  <rect x="{x}" y="{y}" width="{cell_size}" height="{cell_size}" '
                f'fill="{palette[idx]}" stroke="rgba(255,255,255,0.22)" stroke-width="1"/>'
            )

    for r in range(n):
        for c in range(n):
            sq = r * n + c
            idx = owner[sq]
            x = pad + c * cell_size
            y = pad + r * cell_size
            if r == 0 or owner[(r - 1) * n + c] != idx:
                svg.append(f'  <line x1="{x}" y1="{y}" x2="{x + cell_size}" y2="{y}" stroke="#1e1e1e" stroke-width="3" stroke-linecap="square"/>')
            if r == n - 1 or owner[(r + 1) * n + c] != idx:
                svg.append(f'  <line x1="{x}" y1="{y + cell_size}" x2="{x + cell_size}" y2="{y + cell_size}" stroke="#1e1e1e" stroke-width="3" stroke-linecap="square"/>')
            if c == 0 or owner[r * n + (c - 1)] != idx:
                svg.append(f'  <line x1="{x}" y1="{y}" x2="{x}" y2="{y + cell_size}" stroke="#1e1e1e" stroke-width="3" stroke-linecap="square"/>')
            if c == n - 1 or owner[r * n + (c + 1)] != idx:
                svg.append(f'  <line x1="{x + cell_size}" y1="{y}" x2="{x + cell_size}" y2="{y + cell_size}" stroke="#1e1e1e" stroke-width="3" stroke-linecap="square"/>')

    # Footer displaying the exact decodable ID
    footer_y = pad + board_px + 26
    svg.append(
        f'  <text x="{pad}" y="{footer_y}" font-family="ui-monospace, SFMono-Regular, Menlo, monospace" '
        f'font-size="12" font-weight="600" fill="#333">ID: {tiling_id}</text>'
    )

    # Sidebar legend
    lx = pad + board_px + 24
    ly = pad + 18
    svg.append(f'  <text x="{lx}" y="{ly}" font-size="15" font-weight="700" fill="#222">Solvable 8-Octomino Set</text>')

    for idx, (pid, _, cells, delta) in enumerate(ordered_sol):
        item_y = ly + 26 + idx * 58
        color = palette[idx]
        shape = shapes[pid]
        light_c = (8 + delta) // 2
        dark_c = 8 - light_c

        mini = 7
        for sr, sc in shape:
            svg.append(
                f'  <rect x="{lx + sc * mini}" y="{item_y + sr * mini}" '
                f'width="{mini}" height="{mini}" fill="{color}" stroke="#1e1e1e" stroke-width="0.7"/>'
            )

        text_x = lx + 64
        svg.append(
            f'  <text x="{text_x}" y="{item_y + 11}" font-size="13" font-weight="600" fill="#222">'
            f'#{pid:03d} ({light_c}L:{dark_c}D)</text>'
        )
        coord_str = " ".join(f"({sq // n},{sq % n})" for sq in sorted(cells))
        svg.append(
            f'  <text x="{text_x}" y="{item_y + 26}" font-size="9.5" fill="#555">{coord_str}</text>'
        )

    svg.append("</svg>")
    with open(filename, "w", encoding="utf-8") as f:
        f.write("\n".join(svg))
    return filename, tiling_id

# ---------------------------------------------------------------------------
# 5. Main Execution & Round-Trip Verification
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    shapes, solution, elapsed, nodes = solve_single_8x8(seed=None)
    svg_path, tiling_id = render_solution_svg(8, shapes, solution)

    print(f"Solved in {elapsed:.3f}s ({nodes:,} nodes)")
    print(f"Unique Tiling ID: {tiling_id}\n")

    # Verify round-trip decoding directly from the saved SVG file
    extracted_id, (_, decoded_solution) = decode_from_svg(svg_path, shapes=shapes)
    assert sorted(solution, key=lambda p: p[0]) == sorted(decoded_solution, key=lambda p: p[0])

    for pid, _, cells, delta in sorted(decoded_solution, key=lambda p: p[0]):
        light_c = (8 + delta) // 2
        dark_c = 8 - light_c
        board_coords = [(sq // 8, sq % 8) for sq in sorted(cells)]
        print(f"  Octomino #{pid:03d} | {light_c}L:{dark_c}D | Cells: {board_coords}")

    print(f"\nVerified round-trip decode from {svg_path}")