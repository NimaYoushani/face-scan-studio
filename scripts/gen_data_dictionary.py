#!/usr/bin/env python3
"""Generate docs/DATA_DICTIONARY.md (spec section 35.3, item 6).

    python scripts/gen_data_dictionary.py            # (re)write docs/DATA_DICTIONARY.md
    python scripts/gen_data_dictionary.py --check    # exit 1 if the file is stale or a field has no description
    python scripts/gen_data_dictionary.py --explain scan.json:capture.device.kind

Where the content comes from
  * the structure of every JSON file (field paths, types, required, enums, ranges) - from schemas/*.schema.json, merged with
    every field that the committed sample packages in samples/*.zip actually contain (free-form objects such as
    `capture.device` or `thresholds` are not fully described by a schema, but they are real data and must be defined);
  * the Persian definition of every field - scripts/data_dictionary_fields.py (FIELD_FA);
  * the explanatory chapters (coordinates, units, formulas, statuses, binary formats) - scripts/data_dictionary_text.py;
  * the catalogues of landmarks and measurements - read from the sample package, so they can never disagree with the code.

A field without a description is an ERROR (the dictionary must define ALL fields).  Edit the two text modules, never the
generated Markdown, then run this script again; backend/tests/test_data_dictionary.py fails when the two disagree.

Field description keys (see data_dictionary_fields.py): "file:^path" = exactly this path in this file;
"file:a.b" = any path ending in a.b inside this file; "a.b" = any path ending in a.b anywhere; "*" matches one path segment.
The longest / most specific key wins.
"""
from __future__ import annotations

import argparse
import io
import json
import re
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

OUT = ROOT / "docs" / "DATA_DICTIONARY.md"
SCHEMAS = ROOT / "schemas"
SAMPLES = ROOT / "samples"
SAMPLE_FILES = ("sample_experimental_metric_calibration.zip", "sample_no_metric_calibration.zip")   # first = the richer one

JSON_FILES = {                      # package path -> schema file
    "manifest.json": "manifest.schema.json",
    "scan.json": "scan.schema.json",
    "landmarks.json": "landmarks.schema.json",
    "measurements.json": "measurements.schema.json",
    "calibration.json": "calibration.schema.json",
    "quality.json": "quality.schema.json",
    "training/training_record.json": "training_record.schema.json",
}
# objects whose KEYS are data (counters, histograms): documented once as `{key}`
DYNAMIC_MAPS = {
    "scan.json": {"capture.frame_counts", "capture.rates.reject_codes"},
    "quality.json": {"frame_counts", "frame_quality_status_histogram", "frame_warning_histogram", "rates.reject_codes"},
    "measurements.json": {"status_counts"},
}
# sub-trees documented once in their own chapter instead of in every file table
COLLAPSED = {"scan.json": {"thresholds"}, "quality.json": {"thresholds"}}
JSON_TYPE = {str: "string", bool: "boolean", int: "integer", float: "number", type(None): "null", list: "array", dict: "object"}


# ------------------------------------------------------------------------------------------------ tree of fields
@dataclass
class Node:
    name: str
    path: str
    types: set = field(default_factory=set)
    required: Optional[bool] = None            # None = not constrained by a schema
    constraints: list = field(default_factory=list)
    children: dict = field(default_factory=dict)
    in_schema: bool = False
    example: Any = None

    def child(self, name: str) -> "Node":
        if name not in self.children:
            path = f"{self.path}.{name}" if self.path and not name.startswith("[") else f"{self.path}{name}"
            self.children[name] = Node(name, path)
        return self.children[name]


class Schemas:
    def __init__(self, directory: Path):
        self.docs = {p.name: json.loads(p.read_text(encoding="utf-8")) for p in directory.glob("*.schema.json")}

    def resolve(self, ref: str, current: str) -> tuple[dict, str]:
        file, _, pointer = ref.partition("#")
        file = file or current
        node: Any = self.docs[file]
        for part in [p for p in pointer.split("/") if p]:
            node = node[part]
        return node, file

    def flatten(self, schema: dict, current: str) -> dict:
        """Merge $ref / allOf / oneOf / anyOf into ONE description: types, enum, props, items, required, constraints."""
        out: dict = {"types": set(), "props": {}, "required": set(), "items": None, "extra": None, "constraints": []}

        def merge(s: dict, cur: str, nullable_branch: bool = False) -> None:
            if "$ref" in s:
                target, cur2 = self.resolve(s["$ref"], cur)
                merge(target, cur2, nullable_branch)
            t = s.get("type")
            if t is not None:
                out["types"].update([t] if isinstance(t, str) else t)
            if "const" in s:
                out["types"].add(JSON_TYPE.get(type(s["const"]), "string"))
                out["constraints"].append(f"= {json.dumps(s['const'], ensure_ascii=False)}")
            if "enum" in s:
                out["types"].update(JSON_TYPE.get(type(v), "string") for v in s["enum"])
                out["constraints"].append("enum: " + " \\| ".join(str(v) for v in s["enum"]))
            for key, label in (("pattern", "pattern"), ("minimum", "≥"), ("maximum", "≤"), ("exclusiveMinimum", ">"),
                               ("minLength", "minLength"), ("minItems", "minItems"), ("maxItems", "maxItems")):
                if key in s:
                    out["constraints"].append(f"{label} {s[key]}")
            for name, sub in (s.get("properties") or {}).items():
                prev = out["props"].get(name)
                out["props"][name] = (prev or []) + [(sub, cur)]
            out["required"].update(s.get("required") or [])
            if "items" in s:
                out["items"] = (s["items"], cur)
            if isinstance(s.get("additionalProperties"), dict):
                out["extra"] = (s["additionalProperties"], cur)
            for branch in s.get("allOf") or []:
                if "if" in branch and "properties" not in branch and "required" not in branch:
                    continue                                              # conditional rules are described in prose
                merge({k: v for k, v in branch.items() if k not in ("if", "then", "else")}, cur)
            for key in ("oneOf", "anyOf"):
                for branch in s.get(key) or []:
                    merge(branch, cur, True)

        merge(schema, current)
        return out

    def build(self, parent: Node, schema: dict, current: str, required: Optional[bool]) -> None:
        parent.in_schema = True
        if required is not None:
            parent.required = required
        flat = self.flatten(schema, current)
        parent.types.update(flat["types"])
        for c in flat["constraints"]:
            if c not in parent.constraints:
                parent.constraints.append(c)
        for name, variants in flat["props"].items():
            child = parent.child(name)
            for sub, cur in variants:
                self.build(child, sub, cur, name in flat["required"])
        if flat["items"] is not None:
            sub, cur = flat["items"]
            self.build(parent.child("[]"), sub, cur, None)
        if flat["extra"] is not None:
            sub, cur = flat["extra"]
            self.build(parent.child("{key}"), sub, cur, None)


def add_sample(node: Node, value: Any, dynamic: set, depth: int = 0) -> None:
    node.types.add(JSON_TYPE.get(type(value), "string"))
    if isinstance(value, dict):
        for k, v in value.items():
            name = "{key}" if node.path in dynamic else k
            add_sample(node.child(name), v, dynamic, depth + 1)
    elif isinstance(value, list):
        for item in value[:300]:
            add_sample(node.child("[]"), item, dynamic, depth + 1)
    elif node.example is None and value is not None:
        node.example = value


# ------------------------------------------------------------------------------------------------ descriptions
def _segments(path: str) -> list[str]:
    return path.split(".") if path else []


def _match(pattern: str, path: str) -> Optional[int]:
    """Score of `pattern` for `path`, or None."""
    anchored = pattern.startswith("^")
    qs, ps = _segments(pattern.lstrip("^")), _segments(path)
    if len(qs) > len(ps) or (anchored and len(qs) != len(ps)):
        return None
    tail = ps[len(ps) - len(qs):]
    if all(q == "*" or q == p for q, p in zip(qs, tail)):
        return (1000 if anchored else 0) + len(qs) * 10 - sum(1 for q in qs if q == "*")      # literal beats wildcard
    return None


def describe(fields: dict, file: str, path: str) -> tuple[Optional[str], Optional[str]]:
    """(description, matching key) for a path of a file."""
    best: tuple[int, Optional[str], Optional[str]] = (-1, None, None)
    for key, text in fields.items():
        scope, _, pattern = key.partition(":") if ":" in key else (None, "", key)
        if scope is not None and scope != file:
            continue
        score = _match(pattern, path)
        if score is None:
            continue
        score += 1 if scope else 0
        if score > best[0]:
            best = (score, text, key)
    return best[1], best[2]


# ------------------------------------------------------------------------------------------------ data
def read_samples() -> list[dict[str, Any]]:
    docs = []
    for name in SAMPLE_FILES:
        path = SAMPLES / name
        if not path.is_file():
            raise SystemExit(f"error: {path} is missing - run  python scripts/make_sample_packages.py  first")
        with zipfile.ZipFile(path) as z:
            docs.append({f: json.loads(z.read(f).decode("utf-8")) for f in JSON_FILES if f in z.namelist()})
    return docs


def add_extra(root: Node, path: str, types: list, required: Optional[bool], constraints: list) -> None:
    """Add a row that neither the schema nor the samples contain (`a[].b` -> nodes a, [], b)."""
    node = root
    for segment in path.split("."):
        base, arrays = segment, 0
        while base.endswith("[]"):
            base, arrays = base[:-2], arrays + 1
        node = node.child(base)
        for _ in range(arrays):
            node = node.child("[]")
    node.types.update(types)
    if required is not None:
        node.required = required
    for c in constraints:
        if c not in node.constraints:
            node.constraints.append(c)


def build_trees(schemas: Schemas, samples: list[dict], extras: Optional[dict] = None) -> dict[str, Node]:
    trees: dict[str, Node] = {}
    for file, schema_name in JSON_FILES.items():
        root = Node("", "")
        schemas.build(root, schemas.docs[schema_name], schema_name, None)
        for sample in samples:
            if file in sample:
                add_sample(root, sample[file], DYNAMIC_MAPS.get(file, set()))
        # a dynamic map that is empty in the samples still gets its `{key}` row
        for dyn in DYNAMIC_MAPS.get(file, set()):
            node = root
            for part in dyn.split("."):
                node = node.child(part)
            node.child("{key}").types.add("integer")
        for path, types, required, constraints in (extras or {}).get(file, []):
            add_extra(root, path, types, required, constraints)
        trees[file] = root
    return trees


def walk(node: Node, collapsed: set):
    """Depth-first rows (parent before children); collapsed sub-trees appear as one row."""
    for child in node.children.values():
        yield child
        if child.path in collapsed:
            continue
        yield from walk(child, collapsed)


def type_text(node: Node) -> str:
    types = set(node.types) or {"object" if node.children else "string"}
    if "integer" in types and "number" in types:
        types.discard("integer")
    order = ["object", "array", "string", "integer", "number", "boolean", "null"]
    return " \\| ".join(t for t in order if t in types)


def md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def type_of(node: Node, types: dict, file: str) -> str:
    override, _ = describe(types, file, node.path)
    return override if override is not None else type_text(node)


def render_file_table(file: str, root: Node, fields: dict, types: dict, missing: list) -> str:
    lines = ["| فیلد | نوع | الزامی | قید | تعریف |", "|---|---|:-:|---|---|"]
    collapsed = COLLAPSED.get(file, set())
    for node in walk(root, collapsed):
        text, _ = describe(fields, file, node.path)
        if text is None:
            missing.append(f"{file}:{node.path}")
            text = "**(تعریف نشده)**"
        req = "—" if node.required is None else ("✓" if node.required else "")
        cons = "<br>".join(md_cell(c) for c in node.constraints[:3])
        lines.append(f"| `{node.path}` | {type_of(node, types, file)} | {req} | {cons} | {md_cell(text)} |")
    return "\n".join(lines)


def render_thresholds(trees: dict[str, Node], fields: dict, types: dict, samples: list[dict], missing: list) -> str:
    """One table for the `thresholds` block shared by scan.json and quality.json (values = those of the sample)."""
    values = samples[0]["scan.json"]["thresholds"]
    lines = ["| فیلد (زیر `thresholds`) | نوع | مقدار در نمونه | تعریف |", "|---|---|---|---|"]
    root = trees["scan.json"].children["thresholds"]
    for node in walk(root, set()):
        rel = node.path[len("thresholds."):]
        text, _ = describe(fields, "scan.json", node.path)
        if text is None:
            missing.append(f"scan.json:{node.path}")
            text = "**(تعریف نشده)**"
        example = ""
        if not node.children and "[]" not in rel:
            cur: Any = values
            try:
                for part in rel.split("."):
                    cur = cur[part]
                example = json.dumps(cur, ensure_ascii=False)
            except (KeyError, TypeError):
                example = ""
        lines.append(f"| `{rel}` | {type_of(node, types, 'scan.json')} | {md_cell(example)} | {md_cell(text)} |")
    return "\n".join(lines)


def render_catalogues(sample: dict) -> dict[str, str]:
    lm = sample["landmarks.json"]["layers"]
    sem = ["| id | شمارهٔ نقطه در مش MediaPipe | ناحیه (region) | نام فارسی |", "|---|:-:|---|---|"]
    for e in lm["semantic"]:
        sem.append(f"| `{e['id']}` | {e['index']} | `{e['region']}` | {e['name_fa']} |")
    der = ["| id | روش (derivation) | فرمول | ورودی‌ها | نام فارسی |", "|---|---|---|---|---|"]
    for e in lm["derived"]:
        der.append(f"| `{e['id']}` | `{e['derivation']}` | `{e['formula']}` | {', '.join('`' + i + '`' for i in e['input_landmark_ids'])} | {e['name_fa']} |")
    mea = ["| key | نام فارسی | نوع (kind) | واحد | دسته / گروه | روش | فرمول | توضیح تعریف |", "|---|---|---|---|---|---|---|---|"]
    for m in sample["measurements.json"]["measurements"]:
        cat = m["category"] + (f" / {m['group']}" if m.get("group") else "")
        mea.append(f"| `{m['key']}` | {m['name_fa']} | `{m['kind']}` | `{m['unit']}` | {cat} | `{m['method']}` | "
                   f"`{md_cell(m['formula'])}` | {md_cell(m.get('definition_note') or '')} |")
    return {"semantic": "\n".join(sem), "derived": "\n".join(der), "measurements": "\n".join(mea)}


# ------------------------------------------------------------------------------------------------ numbers from the code
def fmt(v: Any) -> str:
    """Number as it appears in the text (Latin digits, no trailing zeros)."""
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, int):
        return str(v)
    return f"{float(v):g}"


def constants() -> dict[str, str]:
    """`@@Q.name@@` (QualityThresholds), `@@G.name@@` (GuidedScanConfig), `@@L.name@@` (Limits), `@@CAP.name@@` (CaptureDefaults)
    and `@@C.NAME@@` (module constants used by the formulas): the text can never quote a number the code does not use."""
    import dataclasses

    from app.config import CaptureDefaults, GuidedScanConfig, Limits, QualityThresholds
    from app.engine import calibration as CA
    from app.engine import fusion as FU
    from app.engine import measurement_engine as ME
    from app.engine import quality_analyzer as QA
    from app.engine import quality_report as QR

    out: dict[str, str] = {}
    for prefix, obj in (("Q", QualityThresholds()), ("G", GuidedScanConfig()), ("L", Limits()), ("CAP", CaptureDefaults())):
        for k, v in dataclasses.asdict(obj).items():
            if isinstance(v, (int, float)):
                out[f"@@{prefix}.{k}@@"] = fmt(v)
    named = {
        "EYE_OPEN_MIN_EAR": QA.EYE_OPEN_MIN_EAR, "MOUTH_OPEN_MAX_RATIO": QA.MOUTH_OPEN_MAX_RATIO,
        "GOOD_LUMA_LO": QA.GOOD_LUMA[0], "GOOD_LUMA_HI": QA.GOOD_LUMA[1], "OK_MIN": QR.OK_MIN, "LIMITED_MIN": QR.LIMITED_MIN,
        "SIGMA_REF": FU.SIGMA_REF, "MIN_VISIBLE_WEIGHT": FU.MIN_VISIBLE_WEIGHT, "MAX_ALIGN_ROTATION_DEG": FU.MAX_ALIGN_ROTATION_DEG,
        "IRIS_PRIOR_MM": CA.IRIS_PRIOR_MM, "IRIS_PRIOR_SD_MM": CA.IRIS_PRIOR_SD_MM, "MODEL_ERROR_FLOOR": CA.MODEL_ERROR_FLOOR,
        "IRIS_MIN_VISIBLE_WEIGHT": CA.IRIS_MIN_VISIBLE_WEIGHT, "FACE_WIDTH_MM_LO": ME.MM_FACE_WIDTH_RANGE[0],
        "FACE_WIDTH_MM_HI": ME.MM_FACE_WIDTH_RANGE[1],
    }
    import inspect

    from app.engine.scan_controller import GuidedScanController
    from app.services import frame_processor as FP

    import importlib

    VS = importlib.import_module("app.validation.validate_scan_package")       # (the package re-exports the function under this name)
    named["TOP_K"] = inspect.signature(GuidedScanController.__init__).parameters["top_k"].default
    named["MAX_CONSECUTIVE_INFERENCE_ERRORS"] = FP.MAX_CONSECUTIVE_INFERENCE_ERRORS
    named["ZIP_MAX_ENTRIES"] = VS.MAX_ENTRIES
    named["ZIP_MAX_TOTAL_MB"] = VS.MAX_TOTAL_BYTES // 2 ** 20
    named["ZIP_MAX_ENTRY_MB"] = VS.MAX_ENTRY_BYTES // 2 ** 20
    named["ZIP_MAX_RATIO"] = VS.MAX_RATIO
    for k, v in named.items():
        out[f"@@C.{k}@@"] = fmt(v)
    return out


def render_warning_table(conditions: dict[str, str]) -> str:
    """One row per frame-quality warning code of the analyzer; the condition text comes from the text module, so a new code
    without a documented condition (or a stale entry) stops the generator instead of silently drifting."""
    from app.engine.quality_analyzer import BLOCKING, MESSAGES_FA

    missing = [c for c in MESSAGES_FA if c not in conditions]
    stale = [c for c in conditions if c not in MESSAGES_FA]
    if missing or stale:
        raise SystemExit(f"WARNING_CONDITIONS (scripts/data_dictionary_text_quality.py) out of sync with "
                         f"quality_analyzer.MESSAGES_FA: missing={missing} stale={stale}")
    lines = ["| کد | `severity` | شرط | پیام نمایش‌داده‌شده به کاربر |", "|---|:-:|---|---|"]
    for code, msg in MESSAGES_FA.items():
        lines.append(f"| `{code}` | `{'blocking' if code in BLOCKING else 'advisory'}` | {conditions[code]} | {md_cell(msg)} |")
    return "\n".join(lines)


def render_range_table() -> str:
    """Plausibility ranges of every measurement (the `failed_validation` rule), read from the measurement engine."""
    from app.engine import measurement_engine as ME

    lo, hi = ME.MM_FACE_WIDTH_RANGE
    lines = ["| کلید | نوع | بازهٔ معقول (نسبی یا نسبت) | بازهٔ معقول در `mm` (فقط با کالیبراسیون متریک) |", "|---|---|---|---|"]
    for d in ME.DISTANCES:
        rel = "— (۱ بنا به تعریف)" if d.key == "face_width" else f"{fmt(d.rel_range[0])} تا {fmt(d.rel_range[1])}"
        lines.append(f"| `{d.key}` | `metric_distance` | {rel} | {fmt(lo * d.rel_range[0])} تا {fmt(hi * d.rel_range[1])} |")
    for r in ME.RATIOS:
        lines.append(f"| `{r.key}` | `ratio` | {fmt(r.rng[0])} تا {fmt(r.rng[1])} | — |")
    for key, *_ in ME.THIRDS:
        lines.append(f"| `{key}` | `ratio` | {fmt(ME.THIRDS_RANGE[0])} تا {fmt(ME.THIRDS_RANGE[1])} | — |")
    lines.append(f"| `bilateral_symmetry` | `symmetry` | {fmt(ME.SYMMETRY_RANGE[0])} تا {fmt(ME.SYMMETRY_RANGE[1])} | — |")
    return "\n".join(lines)


def render_stage_table() -> str:
    from app.config import GuidedScanConfig

    cfg = GuidedScanConfig()
    lines = ["| مرحله | اجباری | yaw مجاز (°) | pitch مجاز (°) | حداکثر \\|roll\\| (°) | زاویهٔ هدف راهنما (°) | فریم پیاپی لازم |",
             "|---|:-:|---|---|:-:|:-:|:-:|"]
    for st in cfg.stages:
        hint = "—" if st.target_hint_deg is None else fmt(st.target_hint_deg)
        lines.append(f"| `{st.key}` | {'✓' if st.required else ''} | {fmt(st.yaw[0])} تا {fmt(st.yaw[1])} | "
                     f"{fmt(st.pitch[0])} تا {fmt(st.pitch[1])} | {fmt(st.roll_max)} | {hint} | {st.hold_frames} |")
    return "\n".join(lines)


# ------------------------------------------------------------------------------------------------ assemble
def build_document() -> tuple[str, list[str]]:
    import data_dictionary_fields as F
    import data_dictionary_text as T
    from app import version as V

    schemas = Schemas(SCHEMAS)
    samples = read_samples()
    trees = build_trees(schemas, samples, F.EXTRA_PATHS)
    missing: list[str] = []

    subs = {
        "@@PACKAGE_VERSION@@": V.PACKAGE_VERSION, "@@SCHEMA_VERSION@@": V.SCHEMA_VERSIONS["scan"],
        "@@MAPPING_VERSION@@": V.MAPPING_VERSION, "@@DEFINITION_VERSION@@": V.MEASUREMENT_DEFINITION_VERSION,
        "@@POLICY_VERSION@@": V.POLICY_VERSION, "@@PROTOCOL_VERSION@@": str(V.PROTOCOL_VERSION),
    }

    def sub(text: str) -> str:
        for _ in range(3):                                  # tables may themselves contain placeholders
            if "@@" not in text:
                break
            for k, v in subs.items():
                text = text.replace(k, v)
        return text

    subs.update(constants())
    subs["@@STAGE_TABLE@@"] = render_stage_table()
    subs["@@WARNING_TABLE@@"] = render_warning_table(T.WARNING_CONDITIONS)
    subs["@@RANGE_TABLE@@"] = render_range_table()
    fields = {k: sub(v) for k, v in F.FIELD_FA.items()}
    types = F.FIELD_TYPE

    parts = [sub(T.HEADER)]
    for key in ("S1", "S2", "S3", "S4", "S5", "S6", "S7"):
        parts.append(sub(T.STATIC[key]))
    parts.append(sub(T.TABLES_INTRO))
    for file in JSON_FILES:
        parts.append(f"### `{file}`\n\n{sub(T.FILE_INTRO[file])}\n\n{render_file_table(file, trees[file], fields, types, missing)}\n")
        if file in T.FILE_RULES:
            parts.append(f"**قواعد وابسته بین فیلدها (اعتبارسنج بررسی می‌کند):**\n\n{sub(T.FILE_RULES[file])}\n")
    cat = render_catalogues(samples[0])
    parts.append(sub(T.CATALOGUE_INTRO["semantic"]) + "\n\n" + cat["semantic"] + "\n")
    parts.append(sub(T.CATALOGUE_INTRO["derived"]) + "\n\n" + cat["derived"] + "\n")
    parts.append(sub(T.CATALOGUE_INTRO["measurements"]) + "\n\n" + cat["measurements"] + "\n")
    parts.append(sub(T.THRESHOLDS_INTRO) + "\n\n" + render_thresholds(trees, fields, types, samples, missing) + "\n")
    for key in ("S12", "S13", "S14"):
        parts.append(sub(T.STATIC[key]))
    doc = "\n".join(parts).rstrip() + "\n"
    unresolved = sorted(set(re.findall(r"@@[A-Za-z0-9_.]+@@", doc)))
    if unresolved:
        raise SystemExit("unresolved placeholders in the text modules (typo or removed constant): " + ", ".join(unresolved))
    return doc, missing


def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="gen_data_dictionary.py", description="Generate docs/DATA_DICTIONARY.md.",
                                 epilog=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="do not write; exit 1 if the file is stale or incomplete")
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--explain", metavar="FILE:PATH", help="show which description a field gets")
    a = ap.parse_args(argv)
    if a.explain:
        import data_dictionary_fields as F
        file, _, path = a.explain.partition(":")
        text, key = describe(F.FIELD_FA, file, path)
        print(f"key: {key}\n{text}")
        return 0 if text else 1
    doc, missing = build_document()
    if missing:
        print(f"{len(missing)} field(s) have no description (add them to scripts/data_dictionary_fields.py):", file=sys.stderr)
        for m in missing:
            print("  " + m, file=sys.stderr)
        return 1
    out = Path(a.out)
    if a.check:
        if not out.is_file() or out.read_text(encoding="utf-8") != doc:
            print(f"{out} is stale: run  python scripts/gen_data_dictionary.py", file=sys.stderr)
            return 1
        print("DATA_DICTIONARY.md is up to date and defines every field.")
        return 0
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc, encoding="utf-8")
    print(f"wrote {out}  ({len(doc.splitlines())} lines)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
