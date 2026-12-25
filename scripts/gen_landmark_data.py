#!/usr/bin/env python3
"""Generate backend/app/data/face_topology.json from the installed MediaPipe package.

Why a generated file?
  * The runtime (synthetic/demo mode, exporters, validators, tests) must not need to import
    mediapipe just to know the mesh topology.
  * MediaPipe is the single source of truth: this script derives everything from
    `FaceLandmarksConnections`, and tests/test_topology_data.py re-checks the committed file
    against the installed package (skipped when mediapipe is missing).

Naming: "left"/"right" follow MediaPipe, i.e. the SUBJECT's anatomical side
(subject's right eye appears on the left of an un-mirrored camera image).

Usage:  python scripts/gen_landmark_data.py
"""
from __future__ import annotations

import json
import sys
import warnings
from collections import defaultdict
from pathlib import Path

warnings.filterwarnings("ignore")

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "backend" / "app" / "data" / "face_topology.json"


def edges_of(conns) -> list[tuple[int, int]]:
    return [(int(c.start), int(c.end)) for c in conns]


def adjacency(edges) -> dict[int, set[int]]:
    adj: dict[int, set[int]] = defaultdict(set)
    for a, b in edges:
        adj[a].add(b)
        adj[b].add(a)
    return adj


def components(adj) -> list[list[int]]:
    seen: set[int] = set()
    comps = []
    for v in sorted(adj):
        if v in seen:
            continue
        stack, comp = [v], []
        seen.add(v)
        while stack:
            x = stack.pop()
            comp.append(x)
            for y in adj[x]:
                if y not in seen:
                    seen.add(y)
                    stack.append(y)
        comps.append(sorted(comp))
    return comps


def walk_cycle(adj, start: int, first: int) -> list[int]:
    """Walk a simple cycle starting at `start`, first stepping to `first`."""
    cyc = [start]
    prev, cur = start, first
    while cur != start:
        cyc.append(cur)
        nxt = [n for n in adj[cur] if n != prev]
        if len(nxt) != 1:
            raise RuntimeError(f"vertex {cur} is not on a simple cycle (next={nxt})")
        prev, cur = cur, nxt[0]
        if len(cyc) > len(adj) + 1:
            raise RuntimeError("cycle walk did not close")
    return cyc


def walk_chain(adj, start: int) -> list[int]:
    chain = [start]
    prev, cur = None, start
    while True:
        nxt = [n for n in adj[cur] if n != prev]
        if not nxt:
            return chain
        if len(nxt) != 1:
            raise RuntimeError(f"branching chain at {cur}")
        prev, cur = cur, nxt[0]
        chain.append(cur)


def oriented_triangles(directed: set[tuple[int, int]]) -> list[tuple[int, int, int]]:
    out: dict[int, set[int]] = defaultdict(set)
    for a, b in directed:
        out[a].add(b)
    cands = set()
    for a, b in directed:
        for c in out[b]:
            if (c, a) in directed:
                t = (a, b, c)
                m = t.index(min(t))
                cands.add(t[m:] + t[:m])
    return sorted(cands)


def tri_edges(t):
    a, b, c = t
    return ((a, b), (b, c), (c, a))


def exact_cover(cands, directed):
    """Choose candidate triangles so that every directed tessellation edge is used exactly once."""
    by_edge: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i, t in enumerate(cands):
        for e in tri_edges(t):
            by_edge[e].append(i)
    covered: set[tuple[int, int]] = set()
    chosen: list[int] = []
    remaining = sorted(directed)
    sys.setrecursionlimit(20000)

    def free(i):
        return all(e not in covered for e in tri_edges(cands[i]))

    def solve() -> bool:
        best = None
        for e in remaining:
            if e in covered:
                continue
            opts = [i for i in by_edge[e] if free(i)]
            if best is None or len(opts) < len(best[1]):
                best = (e, opts)
                if len(opts) <= 1:
                    break
        if best is None:
            return True
        for i in best[1]:
            es = tri_edges(cands[i])
            covered.update(es)
            chosen.append(i)
            if solve():
                return True
            chosen.pop()
            covered.difference_update(es)
        return False

    if not solve():
        raise RuntimeError("tessellation directed edges cannot be exactly covered by triangles")
    return [cands[i] for i in chosen]


def main() -> int:
    import mediapipe as mp
    from mediapipe.tasks.python import vision

    C = vision.FaceLandmarksConnections
    sets = {
        "contours": C.FACE_LANDMARKS_CONTOURS,
        "face_oval": C.FACE_LANDMARKS_FACE_OVAL,
        "lips": C.FACE_LANDMARKS_LIPS,
        "left_eye": C.FACE_LANDMARKS_LEFT_EYE,
        "right_eye": C.FACE_LANDMARKS_RIGHT_EYE,
        "left_eyebrow": C.FACE_LANDMARKS_LEFT_EYEBROW,
        "right_eyebrow": C.FACE_LANDMARKS_RIGHT_EYEBROW,
        "left_iris": C.FACE_LANDMARKS_LEFT_IRIS,
        "right_iris": C.FACE_LANDMARKS_RIGHT_IRIS,
        "nose": C.FACE_LANDMARKS_NOSE,
    }
    conn = {k: [list(e) for e in edges_of(v)] for k, v in sets.items()}

    # --- triangles from the directed tessellation edges -------------------------------------
    directed = set(edges_of(C.FACE_LANDMARKS_TESSELATION))
    cands = oriented_triangles(directed)
    tris = exact_cover(cands, directed)
    used = [e for t in tris for e in tri_edges(t)]
    assert len(used) == len(set(used)) == len(directed), "every directed edge must be used exactly once"
    assert {v for t in tris for v in t} == set(range(468)), "triangles must touch all 468 mesh vertices"

    # --- loops / chains ---------------------------------------------------------------------
    loops: dict[str, list[int]] = {}
    oval_adj = adjacency(edges_of(C.FACE_LANDMARKS_FACE_OVAL))
    loops["face_oval"] = walk_cycle(oval_adj, 10, 338)
    assert len(loops["face_oval"]) == 36
    assert loops["face_oval"][8] == 454 and loops["face_oval"][18] == 152 and loops["face_oval"][28] == 234, \
        f"oval anchors differ from assumption: {loops['face_oval']}"

    loops["right_eye"] = walk_cycle(adjacency(edges_of(C.FACE_LANDMARKS_RIGHT_EYE)), 33, 246)
    loops["left_eye"] = walk_cycle(adjacency(edges_of(C.FACE_LANDMARKS_LEFT_EYE)), 263, 466)
    for side in ("right_eye", "left_eye"):
        assert len(loops[side]) == 16
    assert loops["right_eye"][4] == 159 and loops["right_eye"][8] == 133 and loops["right_eye"][12] == 145
    assert loops["left_eye"][4] == 386 and loops["left_eye"][8] == 362 and loops["left_eye"][12] == 374

    lips_adj = adjacency(edges_of(C.FACE_LANDMARKS_LIPS))
    comps = components(lips_adj)
    assert len(comps) == 2 and all(len(c) == 20 for c in comps), [len(c) for c in comps]
    loops["lips_outer"] = walk_cycle(lips_adj, 61, 185)
    loops["lips_inner"] = walk_cycle(lips_adj, 78, 191)
    for name, corner in (("lips_outer", 291), ("lips_inner", 308)):
        assert len(loops[name]) == 20 and loops[name][10] == corner, (name, loops[name])
    assert loops["lips_outer"][5] == 0 and loops["lips_outer"][15] == 17
    assert loops["lips_inner"][5] == 13 and loops["lips_inner"][15] == 14

    chains: dict[str, list[int]] = {}
    for side, upper_start, lower_start in (("right", 70, 46), ("left", 300, 276)):
        adj = adjacency(edges_of(sets[f"{side}_eyebrow"]))
        chains[f"{side}_brow_upper"] = walk_chain(adj, upper_start)
        chains[f"{side}_brow_lower"] = walk_chain(adj, lower_start)
        assert len(chains[f"{side}_brow_upper"]) == 5 and len(chains[f"{side}_brow_lower"]) == 5

    iris_info = {}
    for side in ("right", "left"):
        verts = sorted({v for e in edges_of(sets[f"{side}_iris"]) for v in e})
        iris_info[side] = {"center": min(verts) - 1, "boundary": verts}
    assert iris_info["right"]["center"] == 468 and iris_info["left"]["center"] == 473

    # --- mirror pairs (right = subject's right, left = subject's left) ----------------------------
    pairs: list[list[int]] = []
    pairs += [[r, l] for r, l in zip(loops["right_eye"], loops["left_eye"])]
    for part in ("upper", "lower"):
        pairs += [[r, l] for r, l in zip(chains[f"right_brow_{part}"], chains[f"left_brow_{part}"])]
    pairs.append([468, 473])
    oval = loops["face_oval"]
    pairs += [[oval[len(oval) - k], oval[k]] for k in range(1, 18)]   # pos 1..17 = subject's left side
    for name in ("lips_outer", "lips_inner"):
        loop = loops[name]
        pairs.append([loop[0], loop[10]])                              # mouth corners (right, left)
        for k in range(1, 5):
            pairs.append([loop[k], loop[10 - k]])                      # upper arc
        for k in range(11, 15):
            pairs.append([loop[(10 - k) % 20], loop[k]])               # lower arc
    pairs += [[129, 358], [98, 327]]                                    # nostril wing / nostril base
    flat = [v for p in pairs for v in p]
    assert len(flat) == len(set(flat)), "an index appears in more than one mirror pair"

    data = {
        "generated_by": "scripts/gen_landmark_data.py",
        "mediapipe_version": getattr(mp, "__version__", "unknown"),
        "mesh_vertex_count": 468,
        "landmark_count": 478,
        "naming_note": "left/right = subject's anatomical side (MediaPipe convention)",
        "connections": conn,
        "triangles": [list(t) for t in tris],
        "loops": loops,
        "chains": chains,
        "iris": iris_info,
        "mirror_pairs": pairs,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}  triangles={len(tris)}  mirror_pairs={len(pairs)}  "
          f"size={OUT.stat().st_size} B  mediapipe={data['mediapipe_version']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
