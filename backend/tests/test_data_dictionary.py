"""docs/DATA_DICTIONARY.md (spec 35.3, deliverable 6) against the schemas, the code and FRESHLY exported packages.

scripts/gen_data_dictionary.py builds the dictionary from the schemas, the committed sample packages and hand-written
Persian text modules.  That pipeline cannot stop the document from drifting in three ways, so each has its own tests:

  1. the Markdown is stale, or a field has no definition                (current, check mode, missing definition)
  2. a hand-written chapter contradicts a schema enum or the code        (statuses, limitation codes, validator codes,
                                                                         consent, ZIP layout, GLB / PLY / CSV, catalogues)
  3. the code now writes something the committed samples - the generator's only view of real output - do not show
                                                                         (every field AND type of freshly made packages)

plus document hygiene: the chapter list, `§` references, and the files / tests / routes the text cites.
"""
from __future__ import annotations

import importlib
import json
import re
import struct
import types

import pytest

from app.config import GuidedScanConfig, QualityThresholds
from app.engine.face_landmarker import LandmarkResult
from app.engine.quality_analyzer import FrameQualityAnalyzer
from app.export import exportPackage
from app.services import storage_service as SS
from app.services.demo_scan import run_synthetic_scan
from app.services.finalizer import Consent, ScanInputs, build_artifacts
from app.services.scan_files import write_artifacts
from app.services.scan_manager import INTERRUPT_REASONS, ScanManager
from app.utils.common import iso, new_id
from tests.support.frames import textured_frame
from tests.support.packages import FIXED_NOW, build_package, unpack
from tests.support.scripts import BACKEND, ROOT, load_script

DOC_PATH = ROOT / "docs" / "DATA_DICTIONARY.md"
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64 + b"\xff\xd9"            # the exporter copies frame bytes; their content is irrelevant
FAMILIES = ("zip", "manifest", "schema", "xref", "policy", "model", "preview", "report")
FILE_EXTENSIONS = {"json", "pdf", "csv", "png", "glb", "ply", "jpg", "zip", "md", "py"}


# ================================================================================================ fixtures
@pytest.fixture(scope="module")
def gen():
    return load_script("gen_data_dictionary")


@pytest.fixture(scope="module")
def fields(gen):
    """scripts/data_dictionary_fields.py (the generator has put scripts/ on sys.path)."""
    return importlib.import_module("data_dictionary_fields")


@pytest.fixture(scope="module")
def doc():
    return DOC_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def trees(gen, fields):
    return gen.build_trees(gen.Schemas(gen.SCHEMAS), gen.read_samples(), fields.EXTRA_PATHS)


def _package(gen, blob: bytes, **extra) -> types.SimpleNamespace:
    entries = unpack(blob)
    docs = {name: json.loads(entries[name]) for name in gen.JSON_FILES if name in entries}
    return types.SimpleNamespace(blob=blob, entries=entries, docs=docs, **extra)


@pytest.fixture(scope="module")
def fresh(gen, scan_run, tmp_path_factory):
    """Packages made by the CURRENT code: all consents + raw frames; the experimental calibration; and an interrupted,
    unfinished scan whose phone reported nothing about its camera."""
    tmp = tmp_path_factory.mktemp("dictionary")
    blob, _, art = build_package(scan_run, tmp, calibration="none", store_frames=True, training_export=True, frame_bytes=JPEG,
                                 include_frames=True, include_training=True, name="full")
    full = _package(gen, blob, art=art, zip_name=next((tmp / "full_out").glob("*.zip")).name)
    full.docs["training/training_record.json"] = json.loads(json.dumps(art.training_record))
    full.training_landmarks = json.loads(json.dumps(art.training_landmarks))

    blob, _, art = build_package(scan_run, tmp, calibration="iris_prior", name="iris")
    iris = _package(gen, blob, art=art)

    partial = run_synthetic_scan(iris_diameter_mm=12.0, max_seconds=6.0)         # only the first stage(s) are done
    device = ScanManager._device_info(None, {}, types.SimpleNamespace(demo=False, user_agent=None))    # phone sent nothing
    art = build_artifacts(ScanInputs(
        scan_id=new_id(), created_at=iso(), settings=partial.settings, model_info=partial.provider.info,
        controller=partial.controller, counters=partial.counters(), consent=Consent(granted_at=iso()), device=device,
        started_at=iso(), ended_at=iso(), calibration_provider="iris_prior", interrupted=True,
        interruption={"reason": "camera_disconnected", "at": iso(), "frames_received": len(partial.outcomes),
                      "required_stages_complete": bool(partial.controller.required_done)},
        finalize_reason="interrupted"))
    scan_dir = tmp / "interrupted"
    write_artifacts(scan_dir, art)
    blob = exportPackage(scan_dir, tmp / "interrupted_out", now=FIXED_NOW).path.read_bytes()
    return types.SimpleNamespace(full=full, iris=iris, interrupted=_package(gen, blob, art=art))


# ================================================================================================ document helpers
def section(text: str, heading: str) -> str:
    """The part of `text` from the heading line starting with `heading` up to the next heading of the same or a higher level."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(heading))
    level = len(heading) - len(heading.lstrip("#"))
    end = next((i for i in range(start + 1, len(lines)) if re.match(rf"#{{1,{level}}} ", lines[i])), len(lines))
    return "\n".join(lines[start:end])


def rows(text: str) -> list[list[str]]:
    """Cells of every Markdown table row (separator rows dropped; `\\|` stays inside its cell)."""
    out = []
    for line in text.splitlines():
        if line.startswith("|") and not re.fullmatch(r"\|[-:| ]+\|", line):
            out.append([c.strip() for c in re.split(r"(?<!\\)\|", line)[1:-1]])
    return out


def ids(text: str) -> list[str]:
    """Every `code span` of the text, in order."""
    return re.findall(r"`([^`\n]+)`", text)


def enum_of(schema_file: str, pointer: str) -> list[str]:
    node = json.loads((ROOT / "schemas" / schema_file).read_text(encoding="utf-8"))
    for part in pointer.split("/"):
        node = node[part]
    return node["enum"]


def audit(gen, fields, file: str, root, value) -> tuple[list[str], list[str]]:
    """(undocumented paths, values whose JSON type the type column does not allow) of a parsed document.
    A data-keyed map is documented once as `{key}`, so that child covers any key."""
    unknown: set[str] = set()
    wrong: set[str] = set()

    def visit(node, val, path):
        kind = gen.JSON_TYPE[type(val)]
        declared = {t.strip() for t in gen.type_of(node, fields.FIELD_TYPE, file).replace("\\|", "|").split("|")}
        if kind not in declared and not (kind == "integer" and "number" in declared):
            wrong.add(f"{path or '<root>'}: a {kind} where the dictionary says {sorted(declared)}")
        if isinstance(val, dict):
            for key, item in val.items():
                child = node.children.get(key) or node.children.get("{key}")
                where = f"{path}.{key}" if path else key
                if child is None:
                    unknown.add(where)
                else:
                    visit(child, item, where)
        elif isinstance(val, list):
            child = node.children.get("[]")
            for item in val:
                if child is None:
                    unknown.add(f"{path}[]")
                else:
                    visit(child, item, f"{path}[]")

    visit(root, value, "")
    return sorted(unknown), sorted(wrong)


# ================================================================================================ 1. the file is current
def test_dictionary_is_current_and_defines_every_field(gen, doc):
    text, missing = gen.build_document()
    assert missing == [], "fields without a definition (add them to scripts/data_dictionary_fields*.py): " + ", ".join(missing)
    assert text == doc, "docs/DATA_DICTIONARY.md is stale - run: python scripts/gen_data_dictionary.py"
    assert "@@" not in doc and "(تعریف نشده)" not in doc


def test_check_mode_and_regeneration(gen, doc, tmp_path, capsys):
    assert gen.main(["--check"]) == 0
    assert "up to date" in capsys.readouterr().out
    stale = tmp_path / "DATA_DICTIONARY.md"
    stale.write_text(doc + "an edit made by hand\n", encoding="utf-8")
    assert gen.main(["--check", "--out", str(stale)]) == 1
    assert "stale" in capsys.readouterr().err
    assert gen.main(["--check", "--out", str(tmp_path / "missing.md")]) == 1
    assert gen.main(["--out", str(stale)]) == 0                                    # regenerating overwrites the hand edit
    assert stale.read_text(encoding="utf-8") == doc
    assert gen.main(["--check", "--out", str(stale)]) == 0


def test_a_field_without_definition_is_an_error(gen, fields, monkeypatch, tmp_path, capsys):
    key = "scan.json:^capture.device.kind"
    assert key in fields.FIELD_FA
    monkeypatch.setattr(fields, "FIELD_FA", {k: v for k, v in fields.FIELD_FA.items() if k != key})
    _, missing = gen.build_document()
    assert "scan.json:capture.device.kind" in missing
    target = tmp_path / "out.md"
    assert gen.main(["--out", str(target)]) == 1 and not target.exists()           # refuses to write an incomplete dictionary
    assert "capture.device.kind" in capsys.readouterr().err


def test_explain_shows_which_definition_a_field_gets(gen, capsys):
    assert gen.main(["--explain", "scan.json:capture.device.kind"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("key: scan.json:^capture.device.kind") and "demo-feeder" in out
    assert gen.main(["--explain", "scan.json:no.such.field"]) == 1


def test_every_description_key_still_matches_a_field(gen, fields, trees):
    """A definition for a field that no longer exists is drift in the other direction."""
    paths = {file: [n.path for n in gen.walk(root, set())] for file, root in trees.items()}
    stale = []
    for key in [*fields.FIELD_FA, *fields.FIELD_TYPE]:
        scope, pattern = key.split(":", 1) if ":" in key else (None, key)
        files = [scope] if scope else list(paths)
        if not any(gen._match(pattern, p) is not None for f in files for p in paths.get(f, [])):
            stale.append(key)
    assert stale == []


# ================================================================================================ 2. document hygiene
def test_chapters_are_numbered_and_listed_in_the_contents(doc):
    chapters = re.findall(r"^## (\d+)\. (.+)$", doc, flags=re.M)
    assert [int(n) for n, _ in chapters] == list(range(1, 15))
    assert re.findall(r"^(\d+)\. (.+)$", section(doc, "## فهرست"), flags=re.M) == chapters


def test_section_references_point_to_existing_headings(doc):
    headings = set(re.findall(r"^#{2,3} (\d+(?:\.\d+)?)[. ]", doc, flags=re.M))
    refs = re.findall(r"§(\d+(?:\.\d+)?)", doc)
    assert len(refs) > 50 and len(headings) > 40
    assert sorted({r for r in refs if r not in headings}) == []


def test_cited_files_tests_and_routes_exist(doc):
    tokens = set(ids(doc))
    for token in sorted(t for t in tokens if t.startswith(("docs/", "schemas/", "scripts/", "samples/", "backend/", "frontend/", "data/"))):
        assert list(ROOT.glob(token.rstrip("/"))), f"the document cites {token}, which does not exist"
    for token in sorted(t for t in tokens if t.startswith("app/")):
        assert list(BACKEND.glob(token)), f"the document cites {token}, which does not exist"
    tests = "\n".join(p.read_text(encoding="utf-8") for p in (BACKEND / "tests").glob("test_*.py"))
    cited = sorted(t for t in tokens if re.fullmatch(r"test_[a-z0-9_]+", t))
    assert cited, "the document no longer cites a test - update this check"
    for name in cited:
        assert re.search(rf"def {name}\b", tests) or (BACKEND / "tests" / f"{name}.py").is_file(), f"cited test {name} does not exist"
    contract = re.sub(r"\{[^}]+\}", "{}", (ROOT / "docs" / "API_CONTRACT.md").read_text(encoding="utf-8"))
    routes = [t for t in tokens if re.match(r"(GET|POST|PUT|DELETE) /api/", t)]
    assert routes
    for route in routes:
        assert re.sub(r"\{[^}]+\}", "{}", route) in contract, f"the document cites {route}, which docs/API_CONTRACT.md does not describe"


# ================================================================================================ 3. prose chapters vs schemas and code
ENUM_CASES = [      # (what, schema file, JSON pointer, heading of the chapter, is the first table column EXACTLY this enum?)
    ("coordinate_space", "common.schema.json", "$defs/coordinate_space", "### 2.2", True),
    ("unit", "common.schema.json", "$defs/unit", "## 3.", True),
    ("measurement_status", "common.schema.json", "$defs/measurement_status", "### 5.4", True),
    ("calibration_status", "common.schema.json", "$defs/calibration_status", "### 5.6", True),
    ("landmark_status", "landmarks.schema.json", "$defs/entry_common/properties/status", "### 5.5", False),
    ("dimension_status", "quality.schema.json", "$defs/dimension/properties/status", "### 5.7", False),
    ("quality_status", "common.schema.json", "$defs/quality_status", "### 6.6", False),
    ("stage_status", "scan.schema.json", "properties/guided_scan/properties/stages/items/properties/status", "### 5.2", False),
    ("measurement_kind", "measurements.schema.json", "$defs/measurement/properties/kind", "## 7.", False),
]


@pytest.mark.parametrize("what,schema,pointer,heading,exhaustive", ENUM_CASES, ids=[c[0] for c in ENUM_CASES])
def test_documented_values_match_the_schema_enum(doc, what, schema, pointer, heading, exhaustive):
    values = enum_of(schema, pointer)
    text = section(doc, heading)
    assert [v for v in values if v not in ids(text)] == [], f"{what}: a schema value is not described in {heading}"
    if exhaustive:                                       # the table lists every value, and nothing else
        listed = [ids(r[0])[0] for r in rows(text) if r and ids(r[0])]
        assert sorted(listed) == sorted(values), f"{what}: the table of {heading} and the schema enum differ"


def test_scan_status_tables_match_the_schema_and_the_code(doc):
    groups: dict[str, list[str]] = {}
    field = None
    for cells in rows(section(doc, "### 5.1")):
        if cells and ids(cells[0]):
            field = ids(cells[0])[-1]
        if field and len(cells) > 1 and ids(cells[1]):
            groups.setdefault(field, []).append(ids(cells[1])[0])
    assert sorted(groups["status"]) == sorted(enum_of("scan.schema.json", "properties/status"))
    assert sorted(groups["finalize_reason"]) == sorted(enum_of("scan.schema.json", "properties/finalize_reason"))
    assert sorted(groups["interruption.reason"]) == sorted(INTERRUPT_REASONS)


def test_lifecycle_statuses_match_the_storage_layer(doc):
    m = re.search(r"نیستند\):(.*?)\(فعال\)(.*?)\(پایانی\)", section(doc, "### 5.1"), re.S)
    assert m, "the sentence listing the API-only statuses in 5.1 changed shape - update this check"
    assert set(ids(m.group(1))) == set(SS.ACTIVE_STATUSES)
    assert set(ids(m.group(2))) == set(SS.TERMINAL_STATUSES)
    assert set(enum_of("scan.schema.json", "properties/status")) <= set(SS.TERMINAL_STATUSES)


def test_stage_skip_reasons_match_the_controller(doc):
    source = (BACKEND / "app" / "engine" / "scan_controller.py").read_text(encoding="utf-8")
    in_code = set(re.findall(r'self\._skip\([^)]*"([a-z_]+)"\)', source))
    stage_statuses = set(enum_of("scan.schema.json", "properties/guided_scan/properties/stages/items/properties/status"))
    in_doc = set(ids(section(doc, "### 5.2"))) - stage_statuses - {"skip_reason"}
    assert in_code and in_doc == in_code


def test_frame_statuses_are_the_ones_the_analyzer_produces(doc, face, camera):
    analyzer = FrameQualityAnalyzer(QualityThresholds())
    pts = face.project(0, 0, 0, camera=camera)
    advisory = pts.copy()                                                          # eyes closed + mouth open: advisory only
    for up, low in ((159, 145), (386, 374)):
        advisory[up] = advisory[low] + (advisory[up] - advisory[low]) * 0.1
    advisory[14, 1] += 0.05
    produced = {
        "no_face": analyzer.analyze(textured_frame(720, 1280), None),
        "acceptable": analyzer.analyze(textured_frame(720, 1280, pts), LandmarkResult(pts, 1)),
        "warning": analyzer.analyze(textured_frame(720, 1280, advisory), LandmarkResult(advisory, 1)),
        "rejected": analyzer.analyze(textured_frame(720, 1280, pts, blur=6.0), LandmarkResult(pts, 1)),
    }
    assert {name: q.status for name, q in produced.items()} == {name: name for name in produced}
    text = section(doc, "### 5.3")
    assert sorted(ids(r[0])[0] for r in rows(text) if r and ids(r[0])) == sorted(produced)
    assert {name for name, q in produced.items() if q.eligible} == {"acceptable", "warning"}       # as the text under the table says
    assert "`acceptable` یا `warning`" in text


def test_calibration_statuses_the_dictionary_says_are_produced_are_the_ones_that_are(doc, fresh):
    produced = {p.docs["calibration.json"]["profile"]["status"] for p in (fresh.full, fresh.iris, fresh.interrupted)}
    claimed = {ids(r[0])[0] for r in rows(section(doc, "### 5.6")) if len(r) > 2 and ids(r[0]) and r[2].startswith("بله")}
    assert produced == claimed == {"not_calibrated", "metric_estimated"}


def test_quality_dimensions_and_limitation_codes_match_the_code(doc, fresh):
    # the dimensions chapter lists exactly the dimensions of a real quality.json
    text = section(doc, "### 6.6")
    listed = {ids(r[0])[0] for r in rows(text) if r and ids(r[0])} - set(enum_of("common.schema.json", "$defs/quality_status"))
    dimensions = set(fresh.iris.docs["quality.json"]["dimensions"])
    assert listed == dimensions
    # the limitation-code table lists exactly the codes quality_report.py can write ...
    source = (BACKEND / "app" / "engine" / "quality_report.py").read_text(encoding="utf-8")
    in_code = set(re.findall(r'lim\(f?"([a-z_]+)', source))
    documented = {re.sub(r":<.*", "", ids(r[0])[0]) for r in rows(section(doc, "### 6.7")) if r and ids(r[0])}
    assert len(in_code) >= 8 and documented == in_code
    # ... and what freshly made packages actually contain is documented, with a known stage / dimension after the colon
    stages = {s.key for s in GuidedScanConfig().stages}
    seen = set()
    for package in (fresh.full, fresh.iris, fresh.interrupted):
        for item in package.docs["quality.json"]["limitations"]:
            stem, _, arg = item["code"].partition(":")
            seen.add(stem)
            assert stem in documented, item["code"]
            if stem in ("view_missing", "view_skipped"):
                assert arg in stages, item["code"]
            if stem in ("dimension_unknown", "dimension_poor"):
                assert arg in dimensions, item["code"]
    assert {"view_missing", "scan_interrupted", "synthetic_demo", "experimental_calibration", "not_calibrated"} <= seen


def test_consent_chapter_matches_the_schema_and_the_exported_consent(doc, fresh):
    text = section(doc, "## 13.")
    items = fresh.full.docs["scan.json"]["consent"]["items"]
    table = {ids(r[0])[0]: r for r in rows(text) if r and ids(r[0]) and len(r) == 3}
    assert set(table) == set(items) == set(SS.CONSENT_ITEMS) | {"cloud_sync"}
    required = {name for name, row in table.items() if row[1] == "✓"}
    assert required == {name for name, item in items.items() if item.get("required")} == {"processing"}
    for package in (fresh.full, fresh.iris, fresh.interrupted):
        assert package.docs["scan.json"]["consent"]["items"]["cloud_sync"]["granted"] is False
    assert fresh.full.docs["scan.json"]["consent"]["policy_version"] in text


# ================================================================================================ 4. the validator chapter
def validator_codes() -> set[str]:
    source = (BACKEND / "app" / "validation" / "validate_scan_package.py").read_text(encoding="utf-8")
    return set(re.findall(rf'"((?:{"|".join(FAMILIES)})\.[a-z0-9_]+)"', source))


def test_validator_families_table_is_complete(doc):
    codes = validator_codes()
    assert len(codes) > 60
    in_table = set(re.findall(r"`([a-z]+)\.\*`", section(doc, "### 12.8")))
    assert in_table == {c.split(".")[0] for c in codes} == set(FAMILIES)


def test_validator_codes_cited_in_the_document_exist(gen, doc, trees):
    codes = validator_codes()
    field_paths = {n.path for root in trees.values() for n in gen.walk(root, set())}
    cited = set()
    for token in ids(doc):
        m = re.fullmatch(rf"(?:{'|'.join(FAMILIES)})\.([a-z][a-z0-9_]*)", token)
        if not m or m.group(1) in FILE_EXTENSIONS:
            continue
        if any(p == token or p.endswith("." + token) for p in field_paths):         # e.g. `model.provider` is a field, not a code
            continue
        cited.add(token)
    assert len(cited) > 15
    assert sorted(cited - codes) == [], "the document cites validator codes that validate_scan_package.py does not emit"


# ================================================================================================ 5. non-JSON files
def test_zip_layout_matches_a_real_package(doc, fresh):
    tree = re.search(r"```\n(face_scan_.*?)```", section(doc, "### 12.1"), re.S).group(1)
    names = set(re.findall(r"\w+\.(?:json|glb|ply|csv|pdf|png)", tree))
    entries = fresh.full.entries
    assert {n for n in names if not n.endswith(".png")} == {n for n in entries if "/" not in n}
    assert {n for n in names if n.endswith(".png")} == {n.split("/")[1] for n in entries if n.startswith("preview/")}
    assert "frames/" in tree and any(n.startswith("frames/") for n in entries)
    assert "training/" in tree and not any(n.startswith("training/") for n in entries)     # synthetic data is never eligible
    assert re.fullmatch(rf"face_scan_{fresh.full.docs['scan.json']['scan_id']}_20261122\.zip", fresh.full.zip_name)
    assert "face_scan_<scan_id>_<yyyymmdd>.zip" in tree
    assert not any(n.startswith("frames/") for n in fresh.iris.entries)


def test_glb_ply_and_csv_descriptions_match_the_files(doc, fresh):
    entries = fresh.iris.entries
    # GLB: the documented asset.extras keys are the real ones
    glb = entries["face_model.glb"]
    length, kind = struct.unpack_from("<II", glb, 12)
    assert kind == 0x4E4F534A
    extras = json.loads(glb[20:20 + length])["asset"]["extras"]
    bullet = re.search(r"- `asset\.extras`(.*?)\n- ", section(doc, "### 12.2"), re.S).group(1)
    assert [i for i in ids(bullet) if re.fullmatch(r"[a-z_]+", i)] == list(extras)
    # PLY: the documented header comments and vertex properties are the real ones
    ply = entries["geometry.ply"]
    header = ply[:ply.index(b"end_header")].decode("ascii").splitlines()
    comment_keys = [line.split()[1] for line in header[1:] if line.startswith("comment ")][1:]         # [0] is the title line
    text = section(doc, "### 12.3")
    assert set(ids(re.search(r"سرصفحه شامل(.*?) است", text, re.S).group(1))) - {"comment"} == set(comment_keys)
    properties = [line.split()[-1] for line in header if line.startswith("property") and "list" not in line]
    assert properties == ["x", "y", "z", "nx", "ny", "nz", "red", "green", "blue", "confidence"]
    assert {w for token in ids(text) for w in token.split()} >= set(properties)
    vertex_count = int(next(line for line in header if line.startswith("element vertex")).split()[-1])
    assert str(vertex_count).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")) in text
    # CSV: BOM, CRLF, and exactly the documented columns
    csv = entries["measurements.csv"]
    assert csv.startswith(b"\xef\xbb\xbf") and b"\r\n" in csv
    documented = ids(re.search(r"ستون.ها:(.*?)\.\n", section(doc, "### 12.4"), re.S).group(1))
    assert csv.decode("utf-8-sig").split("\r\n")[0].split(",") == documented


def test_training_landmarks_keys_match_the_documented_ones(doc, fresh):
    text = section(doc, "### 12.7")
    keys = [t.split()[0] for t in ids(re.search(r"landmarks_training\.json`\s*\((.*?)\)", text, re.S).group(1))]
    assert keys == list(fresh.full.training_landmarks)


# ================================================================================================ 6. fresh output vs the dictionary
@pytest.mark.parametrize("scenario", ["full", "iris", "interrupted"])
def test_every_field_of_freshly_made_packages_is_documented_with_a_matching_type(gen, fields, trees, fresh, scenario):
    package = getattr(fresh, scenario)
    assert {"manifest.json", "scan.json", "landmarks.json", "measurements.json", "calibration.json", "quality.json"} <= set(package.docs)
    for file, value in package.docs.items():
        unknown, wrong = audit(gen, fields, file, trees[file], json.loads(json.dumps(value)))
        assert unknown == [], f"{scenario}: {file} has fields the dictionary does not define"
        assert wrong == [], f"{scenario}: {file} has values of a type the dictionary does not allow"


def test_interrupted_scan_documents_its_interruption(fresh, trees):
    scan = fresh.interrupted.docs["scan.json"]
    assert scan["status"] == "interrupted" and scan["finalize_reason"] == "interrupted"
    assert set(scan["interruption"]) == {"reason", "at", "frames_received", "required_stages_complete"}
    assert set(scan["interruption"]) <= set(trees["scan.json"].children["interruption"].children)
    assert scan["interruption"]["required_stages_complete"] is False
    assert fresh.interrupted.docs["quality.json"]["status"] in ("limited", "insufficient")       # 5.1: at most `limited`


def test_catalogue_tables_list_what_the_code_emits(doc, fresh):
    layers = fresh.iris.docs["landmarks.json"]["layers"]
    semantic = [(ids(r[0])[0], int(r[1]), ids(r[2])[0], r[3]) for r in rows(section(doc, "### 9.1")) if r and r[0].startswith("`")]
    assert semantic == [(e["id"], e["index"], e["region"], e["name_fa"]) for e in layers["semantic"]]
    derived = [(ids(r[0])[0], ids(r[1])[0], tuple(ids(r[3])), r[4]) for r in rows(section(doc, "### 9.2")) if r and r[0].startswith("`")]
    assert derived == [(e["id"], e["derivation"], tuple(e["input_landmark_ids"]), e["name_fa"]) for e in layers["derived"]]
    listed = [(ids(r[0])[0], r[1], ids(r[2])[0], ids(r[3])[0], ids(r[5])[0])
              for r in rows(section(doc, "## 10.")) if r and r[0].startswith("`")]
    emitted = [(m["key"], m["name_fa"], m["kind"], m["unit"], m["method"]) for m in fresh.iris.docs["measurements.json"]["measurements"]]
    assert len(listed) == len(emitted) == 18 and sorted(listed) == sorted(emitted)


def test_threshold_values_in_the_dictionary_are_the_ones_the_code_writes_now(doc, fresh):
    current = fresh.full.docs["scan.json"]["thresholds"]
    checked = 0
    for cells in rows(section(doc, "## 11.")):
        if not cells or not cells[0].startswith("`") or not cells[2]:
            continue
        value = current
        for part in ids(cells[0])[0].split("."):
            value = value[part]
        assert value == json.loads(cells[2]), f"threshold {ids(cells[0])[0]}: the dictionary quotes {cells[2]}, the code writes {value!r}"
        checked += 1
    assert checked > 30
    assert fresh.full.docs["quality.json"]["thresholds"] == current                   # one block, two files (chapter 11)
