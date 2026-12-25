"""Independent, dependency-light STRUCTURAL readers for the binary formats inside a scan package.

Why a separate implementation: the validator must be able to disagree with the exporter. Nothing here imports the
exporter or the engine - only the written format rules (glTF 2.0 binary, PLY, PNG, PDF basics).
Every reader raises `FormatError(code, message)` on the first violation and returns parsed content otherwise.
"""
from __future__ import annotations

import json
import re
import struct
import zlib
from typing import Any

import numpy as np


class FormatError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


# ======================================================================================== GLB (glTF 2.0 binary)
GLB_MAGIC, CHUNK_JSON, CHUNK_BIN = 0x46546C67, 0x4E4F534A, 0x004E4942
_COMPONENT = {5120: ("b", 1), 5121: ("B", 1), 5122: ("h", 2), 5123: ("H", 2), 5125: ("I", 4), 5126: ("f", 4)}
_TYPE_COUNT = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}


def _acc_array(doc: dict, binary: bytes, index: int) -> np.ndarray:
    accessors, views = doc.get("accessors", []), doc.get("bufferViews", [])
    if not isinstance(index, int) or not 0 <= index < len(accessors):
        raise FormatError("glb_bad_accessor_ref", f"accessor index {index!r} out of range")
    acc = accessors[index]
    ctype = acc.get("componentType")
    if ctype not in _COMPONENT:
        raise FormatError("glb_bad_component_type", f"accessor {index}: componentType {ctype!r}")
    if acc.get("type") not in _TYPE_COUNT:
        raise FormatError("glb_bad_accessor_type", f"accessor {index}: type {acc.get('type')!r}")
    count = acc.get("count")
    if not isinstance(count, int) or count < 1:
        raise FormatError("glb_bad_accessor_count", f"accessor {index}: count {count!r}")
    if "bufferView" not in acc:
        raise FormatError("glb_sparse_unsupported", f"accessor {index} has no bufferView")
    bv_i = acc["bufferView"]
    if not isinstance(bv_i, int) or not 0 <= bv_i < len(views):
        raise FormatError("glb_bad_bufferview_ref", f"accessor {index}: bufferView {bv_i!r}")
    bv = views[bv_i]
    code, size = _COMPONENT[ctype]
    ncomp = _TYPE_COUNT[acc["type"]]
    elem = size * ncomp
    stride = bv.get("byteStride", elem)
    if stride != elem:
        raise FormatError("glb_interleaved_unsupported", f"accessor {index}: byteStride {stride} != {elem}")
    start = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    if start % size:
        raise FormatError("glb_unaligned_accessor", f"accessor {index}: offset {start} not a multiple of {size}")
    end = start + count * elem
    if end > bv.get("byteOffset", 0) + bv["byteLength"]:
        raise FormatError("glb_accessor_overrun", f"accessor {index} reads past its bufferView")
    if end > len(binary):
        raise FormatError("glb_accessor_overrun", f"accessor {index} reads past the BIN chunk")
    arr = np.frombuffer(binary, dtype=np.dtype("<" + code), count=count * ncomp, offset=start)
    arr = arr.reshape(count, ncomp) if ncomp > 1 else arr.reshape(count)
    if acc.get("normalized") and ctype in (5121, 5123):
        arr = arr.astype(np.float64) / float(np.iinfo(arr.dtype).max)
    return arr


def parse_glb(data: bytes) -> dict[str, Any]:
    if len(data) < 20:
        raise FormatError("glb_truncated", "file shorter than a GLB header")
    magic, version, length = struct.unpack_from("<III", data, 0)
    if magic != GLB_MAGIC:
        raise FormatError("glb_bad_magic", "missing 'glTF' magic")
    if version != 2:
        raise FormatError("glb_bad_version", f"GLB container version {version} (need 2)")
    if length != len(data):
        raise FormatError("glb_length_mismatch", f"header length {length} != file size {len(data)}")
    off, chunks = 12, []
    while off < len(data):
        if off + 8 > len(data):
            raise FormatError("glb_chunk_truncated", "chunk header cut off")
        clen, ctype = struct.unpack_from("<II", data, off)
        off += 8
        if clen % 4:
            raise FormatError("glb_chunk_unaligned", "chunk length is not a multiple of 4")
        if off + clen > len(data):
            raise FormatError("glb_chunk_truncated", "chunk runs past end of file")
        chunks.append((ctype, data[off:off + clen]))
        off += clen
    if not chunks or chunks[0][0] != CHUNK_JSON:
        raise FormatError("glb_first_chunk_not_json", "first chunk must be JSON")
    if len(chunks) > 2 or (len(chunks) == 2 and chunks[1][0] != CHUNK_BIN):
        raise FormatError("glb_bad_chunks", "expected JSON chunk optionally followed by one BIN chunk")
    try:
        doc = json.loads(chunks[0][1].decode("utf-8").rstrip(" \t\r\n\x00"))
    except Exception as exc:
        raise FormatError("glb_bad_json", f"JSON chunk is not valid JSON: {exc}") from exc
    binary = chunks[1][1] if len(chunks) == 2 else b""
    if not isinstance(doc, dict) or doc.get("asset", {}).get("version") != "2.0":
        raise FormatError("glb_bad_asset", "asset.version must be '2.0'")
    bufs = doc.get("buffers", [])
    if len(bufs) != 1 or not (len(binary) - 3 <= bufs[0].get("byteLength", -1) <= len(binary)):
        raise FormatError("glb_bad_buffer", "buffers[0].byteLength must match the BIN chunk (<= 3 padding bytes)")
    for i, bv in enumerate(doc.get("bufferViews", [])):
        if bv.get("buffer") != 0 or bv.get("byteOffset", 0) + bv.get("byteLength", 0) > bufs[0]["byteLength"]:
            raise FormatError("glb_bad_bufferview", f"bufferViews[{i}] outside buffer 0")
    scenes, nodes, meshes = doc.get("scenes", []), doc.get("nodes", []), doc.get("meshes", [])
    if not meshes or not nodes or not scenes:
        raise FormatError("glb_no_mesh", "no scene/node/mesh")
    for s in scenes:
        for n in s.get("nodes", []):
            if not 0 <= n < len(nodes):
                raise FormatError("glb_bad_node_ref", f"scene refers to node {n}")
    for nd in nodes:
        if "mesh" in nd and not 0 <= nd["mesh"] < len(meshes):
            raise FormatError("glb_bad_mesh_ref", f"node refers to mesh {nd['mesh']}")
    prim = meshes[0]["primitives"][0]
    if prim.get("mode", 4) != 4:
        raise FormatError("glb_not_triangles", "primitive mode must be 4 (TRIANGLES)")
    attrs = prim.get("attributes", {})
    if "POSITION" not in attrs:
        raise FormatError("glb_no_position", "primitive has no POSITION attribute")
    pos = _acc_array(doc, binary, attrs["POSITION"])
    pacc = doc["accessors"][attrs["POSITION"]]
    if pacc.get("componentType") != 5126 or pacc.get("type") != "VEC3":
        raise FormatError("glb_bad_position_type", "POSITION must be FLOAT VEC3")
    if not np.isfinite(pos).all():
        raise FormatError("glb_nonfinite", "POSITION contains NaN/Inf")
    if "min" not in pacc or "max" not in pacc:
        raise FormatError("glb_no_bounds", "POSITION accessor must declare min and max (glTF 2.0 requirement)")
    tol = 1e-5 * max(1.0, float(np.abs(pos).max()))
    if not (np.allclose(pos.min(axis=0), pacc["min"], atol=tol) and np.allclose(pos.max(axis=0), pacc["max"], atol=tol)):
        raise FormatError("glb_bounds_mismatch", "POSITION min/max do not match the data")
    if "indices" not in prim:
        raise FormatError("glb_no_indices", "primitive has no indices")
    idx = _acc_array(doc, binary, prim["indices"])
    iacc = doc["accessors"][prim["indices"]]
    if iacc.get("type") != "SCALAR" or iacc.get("componentType") not in (5121, 5123, 5125):
        raise FormatError("glb_bad_index_type", "indices must be unsigned SCALAR")
    if idx.size % 3:
        raise FormatError("glb_bad_index_count", "index count is not a multiple of 3")
    if int(idx.max()) >= len(pos):
        raise FormatError("glb_index_out_of_range", f"index {int(idx.max())} >= vertex count {len(pos)}")
    out: dict[str, Any] = {"doc": doc, "positions": pos, "indices": idx.reshape(-1, 3), "extras": doc["asset"].get("extras")}
    if "NORMAL" in attrs:
        nrm = _acc_array(doc, binary, attrs["NORMAL"])
        if nrm.shape != pos.shape:
            raise FormatError("glb_attr_count_mismatch", "NORMAL count differs from POSITION")
        ln = np.linalg.norm(nrm, axis=1)
        if not np.all(np.abs(ln - 1.0) < 1e-3):
            raise FormatError("glb_normals_not_unit", "NORMAL vectors must be unit length")
        out["normals"] = nrm
    if "COLOR_0" in attrs:
        col = _acc_array(doc, binary, attrs["COLOR_0"])
        if len(col) != len(pos):
            raise FormatError("glb_attr_count_mismatch", "COLOR_0 count differs from POSITION")
        cacc = doc["accessors"][attrs["COLOR_0"]]
        if cacc["componentType"] != 5126 and not cacc.get("normalized"):
            raise FormatError("glb_color_not_normalized", "integer COLOR_0 must be normalized")
        out["colors"] = col
    return out


# ======================================================================================== PLY
_PLY_TYPES = {"char": "i1", "uchar": "u1", "short": "<i2", "ushort": "<u2", "int": "<i4", "uint": "<u4",
              "float": "<f4", "double": "<f8", "int8": "i1", "uint8": "u1", "int16": "<i2", "uint16": "<u2",
              "int32": "<i4", "uint32": "<u4", "float32": "<f4", "float64": "<f8"}


def parse_ply(data: bytes) -> dict[str, Any]:
    marker = b"end_header\n"
    end = data.find(marker)
    if end < 0 or end > 64 * 1024:
        raise FormatError("ply_no_header_end", "'end_header' line not found")
    try:
        lines = data[:end].decode("ascii").split("\n")
    except UnicodeDecodeError as exc:
        raise FormatError("ply_bad_header", "header is not ASCII") from exc
    if not lines or lines[0].strip() != "ply":
        raise FormatError("ply_bad_magic", "file must start with 'ply'")
    if len(lines) < 2 or lines[1].strip() != "format binary_little_endian 1.0":
        raise FormatError("ply_bad_format", "expected 'format binary_little_endian 1.0'")
    comments: dict[str, str] = {}
    elements: list[dict] = []
    for ln in lines[2:]:
        p = ln.strip().split()
        if not p:
            continue
        if p[0] == "comment":
            key, _, rest = ln.strip()[len("comment "):].partition(" ")
            comments[key] = rest
        elif p[0] == "element":
            if len(p) != 3 or not p[2].isdigit():
                raise FormatError("ply_bad_element", f"bad element line: {ln!r}")
            elements.append({"name": p[1], "count": int(p[2]), "props": []})
        elif p[0] == "property":
            if not elements:
                raise FormatError("ply_bad_property", "property before element")
            if p[1] == "list":
                if len(p) != 5 or p[2] not in _PLY_TYPES or p[3] not in _PLY_TYPES:
                    raise FormatError("ply_bad_property", f"bad list property: {ln!r}")
                elements[-1]["props"].append(("list", p[2], p[3], p[4]))
            else:
                if len(p) != 3 or p[1] not in _PLY_TYPES:
                    raise FormatError("ply_bad_property", f"bad property: {ln!r}")
                elements[-1]["props"].append(("scalar", p[1], p[2]))
        else:
            raise FormatError("ply_bad_header", f"unknown header line: {ln!r}")
    names = [e["name"] for e in elements]
    if names != ["vertex", "face"]:
        raise FormatError("ply_unsupported_elements", f"expected elements vertex, face; got {names}")
    off = end + len(marker)
    vert, face = elements
    if not all(p[0] == "scalar" for p in vert["props"]):
        raise FormatError("ply_bad_vertex", "vertex element must have scalar properties only")
    vdt = np.dtype([(p[2], _PLY_TYPES[p[1]]) for p in vert["props"]])
    nv = vert["count"]
    if off + nv * vdt.itemsize > len(data):
        raise FormatError("ply_truncated", "vertex data truncated")
    verts = np.frombuffer(data, dtype=vdt, count=nv, offset=off)
    off += nv * vdt.itemsize
    if len(face["props"]) != 1 or face["props"][0][0] != "list" or face["props"][0][3] != "vertex_indices":
        raise FormatError("ply_bad_face", "face element must have exactly 'property list ... vertex_indices'")
    _, ct, it, _name = face["props"][0]
    fdt = np.dtype([("n", _PLY_TYPES[ct]), ("i", _PLY_TYPES[it], (3,))])
    nf = face["count"]
    if off + nf * fdt.itemsize > len(data):
        raise FormatError("ply_truncated", "face data truncated")
    faces = np.frombuffer(data, dtype=fdt, count=nf, offset=off)
    off += nf * fdt.itemsize
    if off != len(data):
        raise FormatError("ply_trailing_bytes", f"{len(data) - off} unexpected bytes after the last face")
    if nf and not np.all(faces["n"] == 3):
        raise FormatError("ply_not_triangles", "every face must have exactly 3 vertices")
    idx = faces["i"].astype(np.int64)
    if nf and (idx.min() < 0 or idx.max() >= nv):
        raise FormatError("ply_index_out_of_range", "face index outside the vertex list")
    for ax in ("x", "y", "z"):
        if ax not in vdt.names or not np.isfinite(verts[ax]).all():
            raise FormatError("ply_nonfinite", f"vertex property {ax!r} missing or contains NaN/Inf")
    xyz = np.stack([verts["x"], verts["y"], verts["z"]], axis=1).astype(np.float64)
    return {"comments": comments, "vertex_count": nv, "face_count": nf, "vertices": verts, "positions": xyz,
            "faces": idx, "properties": [p[2] for p in vert["props"]]}


# ======================================================================================== PNG
_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_PNG_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


def parse_png(data: bytes) -> dict[str, Any]:
    if not data.startswith(_PNG_SIG):
        raise FormatError("png_bad_signature", "not a PNG file")
    off, chunks = 8, []
    while off < len(data):
        if off + 12 > len(data):
            raise FormatError("png_truncated", "chunk header cut off")
        (clen,) = struct.unpack_from(">I", data, off)
        ctype = data[off + 4:off + 8]
        body = data[off + 8:off + 8 + clen]
        if off + 12 + clen > len(data):
            raise FormatError("png_truncated", f"chunk {ctype!r} runs past end of file")
        (crc,) = struct.unpack_from(">I", data, off + 8 + clen)
        if zlib.crc32(ctype + body) & 0xFFFFFFFF != crc:
            raise FormatError("png_bad_crc", f"CRC mismatch in chunk {ctype!r}")
        chunks.append((ctype, body))
        off += 12 + clen
    if not chunks or chunks[0][0] != b"IHDR" or len(chunks[0][1]) != 13:
        raise FormatError("png_no_ihdr", "first chunk must be a 13-byte IHDR")
    if chunks[-1][0] != b"IEND":
        raise FormatError("png_no_iend", "last chunk must be IEND (and nothing may follow)")
    w, h, depth, ctype_, comp, filt, inter = struct.unpack(">IIBBBBB", chunks[0][1])
    if w < 1 or h < 1 or w > 20000 or h > 20000:
        raise FormatError("png_bad_size", f"implausible image size {w}x{h}")
    if ctype_ not in _PNG_CHANNELS or comp != 0 or filt != 0:
        raise FormatError("png_bad_ihdr", "unsupported colour type / compression / filter")
    idat = b"".join(b for t, b in chunks if t == b"IDAT")
    if not idat:
        raise FormatError("png_no_idat", "no image data")
    try:
        raw = zlib.decompress(idat)
    except zlib.error as exc:
        raise FormatError("png_bad_idat", f"image data does not decompress: {exc}") from exc
    if inter == 0:
        row = (w * _PNG_CHANNELS[ctype_] * depth + 7) // 8 + 1
        if len(raw) != row * h:
            raise FormatError("png_size_mismatch", f"decoded {len(raw)} bytes, expected {row * h}")
    return {"width": w, "height": h, "bit_depth": depth, "color_type": ctype_, "interlace": inter,
            "chunks": [t.decode("latin1") for t, _ in chunks]}


# ======================================================================================== PDF (basic structure)
def parse_pdf(data: bytes) -> dict[str, Any]:
    if not re.match(rb"%PDF-1\.[0-7]", data[:8]):
        raise FormatError("pdf_bad_header", "missing %PDF-1.x header")
    tail = data[-2048:]
    if b"%%EOF" not in tail:
        raise FormatError("pdf_no_eof", "missing %%EOF marker near the end of the file")
    m = list(re.finditer(rb"startxref\s+(\d+)", tail))
    if not m:
        raise FormatError("pdf_no_startxref", "missing startxref")
    pos = int(m[-1].group(1))
    if not 0 < pos < len(data):
        raise FormatError("pdf_bad_startxref", "startxref points outside the file")
    pages, text = None, None
    try:                                                          # optional deeper check
        import io
        import pypdf
        reader = pypdf.PdfReader(io.BytesIO(data))
        pages = len(reader.pages)
        text = "\n".join((p.extract_text() or "") for p in reader.pages)
    except ImportError:
        pass
    except Exception as exc:
        raise FormatError("pdf_unreadable", f"PDF cannot be parsed: {type(exc).__name__}: {exc}") from exc
    if pages is not None and pages < 1:
        raise FormatError("pdf_no_pages", "PDF has no pages")
    return {"pages": pages, "text": text, "size": len(data)}
