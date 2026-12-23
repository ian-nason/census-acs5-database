#!/usr/bin/env python3
"""Build the census-acs5 database: ACS 2020-2024 five-year Detailed Tables,
an explicitly scoped selection, as one typed DuckDB database.

Product identity: this is a NEW, explicitly scoped product (scope frozen
2026-12-22). It is NOT a reconstruction of any earlier ACS artifact and makes
no byte- or scope-reproduction claim about one.

Scope (frozen):

* Release: 2020-2024 American Community Survey 5-Year Detailed Tables,
  table-based Summary File (the current five-year edition; the 2021-2025
  edition is announced for January 2027).
* Twelve Detailed Tables: B01001 (sex by age), B01003 (total population),
  B03002 (Hispanic or Latino origin by race), B15003 (educational attainment
  25+), B17001 (poverty status by sex by age), B19013 (median household
  income), B19301 (per capita income), B23025 (employment status 16+),
  B25003 (tenure), B25064 (median gross rent), B25070 (gross rent as a
  percentage of household income), B27001 (health insurance coverage by sex
  by age).
* Geography: component '00' only, summary levels 010 (United States),
  040 (states incl. DC and Puerto Rico), 050 (counties and county
  equivalents), 140 (census tracts): 1 + 52 + 3,222 + 85,382 = 88,657 keys.
  The full published GEO_ID is the key; padded FIPS codes are derived only
  at the levels where they are defined.
* Every estimate is paired with its published 90% margin of error. Jam
  (sentinel) values are preserved distinctly: nonpublication, not-applicable,
  insufficient-sample and controlled-estimate codes are NULL + status +
  verbatim code, never zero. Geography frame keys absent from a table's
  source file are materialized as rows with estimate_status
  'geo_absent_from_source_file' - the frame is never shrunk by inner joins.

Tables: estimates (long, one row per frame key x variable), geographies,
variables, acs_tables, sentinel_codes, sources. Views: v_estimates_labeled
(full-detail interface) and v_county_profile (one row per county with
documented derived indicators and Census-method derived MOEs).

Gates (build hard-fails):

  GATE A - source identity: every downloaded file matches the pinned
           SHA-256 + byte size in sources.json.
  GATE B - geography frame: component '00'; summary-level counts exactly
           1 / 52 / 3,222 / 85,382; 88,657 distinct GEO_IDs; GEO_ID prefix
           == SUMLEVEL + COMPONENT; FIPS padding; 52 distinct states at 040.
  GATE C - structure: each .dat header is exactly GEO_ID plus the table's
           shell variables as interleaved _ENNN/_MNNN pairs, in shell order.
  GATE D - row accounting: estimates row count == 236 x 88,657 ==
           20,923,052 exactly; per-table present/absent accounting recorded;
           every .dat GEO_ID is in the published geography file.
  GATE E - sentinel discipline: every non-numeric or jam token observed in
           the data is in the documented set; parsed value XOR code.
  GATE F - published-universe reconciliation: the national (010) row is
           compared against the sum of state (040) rows with and without
           Puerto Rico and the match is recorded (US totals exclude PR).
  GATE G - derived-view integrity: v_county_profile has exactly 3,222 rows,
           one per county frame key; shares are within [0,100]; the
           rent-burden denominator excludes the documented 'not computed'
           cell (B25070_011).

Control checks against the live Census API (data.census.gov values) are a
separate subcommand (spot-check) so the build itself is offline after
download; its receipt is evidence/control-checks.json.

Usage:
    python build_database.py download --workdir DIR [--only FILE_ID]
    python build_database.py pin      --workdir DIR    # write sources.json
    python build_database.py build    --workdir DIR [--out data/census_acs5.duckdb]
    python build_database.py spot-check [--db data/census_acs5.duckdb]
    python build_database.py check-source               # HEAD-only freshness probe

Access note: these public files download with plain requests and no API key;
if a request returns 403, record the evidence and stop - never alter client
identification to work around it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = "https://www2.census.gov/programs-surveys/acs/summary_file/2024/table-based-SF"
DATA_BASE = f"{BASE}/data/5YRData"
DOC_BASE = f"{BASE}/documentation"
API_BASE = "https://api.census.gov/data/2024/acs/acs5"
PERIOD = "2020-2024"
RELEASE = "ACS 2020-2024 5-Year Detailed Tables (table-based Summary File, 2024 vintage)"

DB_MEMORY_LIMIT = os.environ.get("DATAPOND_MEMORY_LIMIT", "6GB")
DB_THREADS = int(os.environ.get("DATAPOND_THREADS", "4"))

SUMLEVELS = {"010": 1, "040": 52, "050": 3222, "140": 85382}
FRAME_KEYS = 88657
TOTAL_VARIABLES = 236  # gate: recomputed from the shells at build time

# Twelve Detailed Tables (scope frozen 2026-12-22). unit is curated; title and
# universe are parsed from the published table shells and cross-checked
# against the API groups listing captured in evidence/docs/.
TABLES: dict[str, str] = {
    "B01001": "count of persons",
    "B01003": "count of persons",
    "B03002": "count of persons",
    "B15003": "count of persons",
    "B17001": "count of persons",
    "B19013": "2024 inflation-adjusted US dollars",
    "B19301": "2024 inflation-adjusted US dollars",
    "B23025": "count of persons",
    "B25003": "count of occupied housing units",
    "B25064": "2024 inflation-adjusted US dollars",
    "B25070": "count of renter-occupied housing units",
    "B27001": "count of persons",
}

# Expected identities from the audited source inventory
# (codex-audit-20261221/linked-source-inventory.json, probed 2026-12-22 UTC).
AUDIT_PINS = {
    "geos": ("b87a1d1a4db9f826d0d133d20cbf7d011932f9ec2cfa74eacf8c9cf387aea344", 90707242),
    "b19301": ("9fc107e98fee7fa49bb8314560205569184fad65fb64b80adb5c5bdd83ccc409", 17123907),
}

# Documented jam (sentinel) values. Source:
# https://www.census.gov/data/developers/data-sets/acs-1year/notes-on-acs-estimate-and-annotation-values.html
# (page last revised 2026-07-20; archived copy in evidence/docs/).
JAM_EST = {
    "-666666666": ("-", "not_computed"),
    "-999999999": ("N", "insufficient_sample"),
    "-888888888": ("(X)", "not_applicable"),
}
JAM_MOE = {
    "-666666666": ("-", "not_computed"),
    "-999999999": ("N", "insufficient_sample"),
    "-888888888": ("(X)", "not_applicable"),
    "-222222222": ("**", "moe_not_computed"),
    "-333333333": ("***", "moe_median_open_ended"),
    "-555555555": ("*****", "controlled_estimate"),
}
SENTINEL_ROWS = [
    ("-666666666", "-", "estimate or margin of error", "not_computed",
     "The estimate could not be computed because there were an insufficient number of "
     "sample observations; for a ratio of medians, one or both medians falls in the lowest "
     "or highest interval of an open-ended distribution; for a 5-year median, the margin of "
     "error was larger than the median itself."),
    ("-999999999", "N", "estimate or margin of error", "insufficient_sample",
     "Cannot be displayed because there were an insufficient number of sample cases in the "
     "selected geographic area."),
    ("-888888888", "(X)", "estimate or margin of error", "not_applicable",
     "The estimate or margin of error is not applicable or not available."),
    ("-222222222", "**", "margin of error", "moe_not_computed",
     "The margin of error could not be computed because there were an insufficient number "
     "of sample observations."),
    ("-333333333", "***", "margin of error", "moe_median_open_ended",
     "The margin of error could not be computed because the median falls in the lowest or "
     "highest interval of an open-ended distribution."),
    ("-555555555", "*****", "margin of error", "controlled_estimate",
     "A margin of error is not appropriate because the corresponding estimate is controlled "
     "to an independent population or housing estimate; it is not a sampled value. It is "
     "stored here as NULL + this status, never as zero."),
    ("", "null", "estimate or margin of error", "null_in_source",
     "An empty field in the source file: no data available for the requested geography."),
    ("(absent row)", "null", "whole geography row", "geo_absent_from_source_file",
     "The geography frame key does not appear in this table's published source file at all. "
     "Materialized here so the frame is never shrunk by joins. Distinct from suppression "
     "and from zero."),
]


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def file_inventory() -> dict[str, dict]:
    files: dict[str, dict] = {}
    for t in TABLES:
        files[t.lower()] = {
            "role": "data",
            "url": f"{DATA_BASE}/acsdt5y2024-{t.lower()}.dat",
            "local": f"acsdt5y2024-{t.lower()}.dat",
            "table_id": t,
        }
    files["geos"] = {"role": "geography", "url": f"{DOC_BASE}/Geos20245YR.txt",
                     "local": "Geos20245YR.txt"}
    files["shells"] = {"role": "documentation", "url": f"{DOC_BASE}/ACS20245YR_Table_Shells.txt",
                       "local": "ACS20245YR_Table_Shells.txt"}
    files["sf_readme"] = {"role": "documentation", "url": f"{DOC_BASE}/README.txt",
                          "local": "SF_README.txt"}
    files["api_groups"] = {"role": "documentation",
                           "url": f"{API_BASE}/groups.json", "local": "acs5_2024_groups.json"}
    return files


# ---------------------------------------------------------------------------
# download / pin
# ---------------------------------------------------------------------------

def download_one(fid: str, cfg: dict, workdir: Path) -> dict:
    dest = workdir / cfg["local"]
    url = cfg["url"]
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url)  # plain request, default client, no key
    h = hashlib.sha256()
    n = 0
    try:
        with urllib.request.urlopen(req, timeout=120) as resp, open(tmp, "wb") as out:
            last_mod = resp.headers.get("Last-Modified")
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                h.update(chunk)
                out.write(chunk)
                n += len(chunk)
    except urllib.error.HTTPError as e:
        if e.code == 403:
            print(f"STOP: HTTP 403 for {url} - recording and stopping per access policy",
                  file=sys.stderr)
            raise SystemExit(3)
        raise
    os.replace(tmp, dest)
    rec = {"url": url, "role": cfg["role"], "local": cfg["local"], "bytes": n,
           "sha256": h.hexdigest(), "http_last_modified": last_mod,
           "retrieved_utc": utcnow()}
    if "table_id" in cfg:
        rec["table_id"] = cfg["table_id"]
    print(f"downloaded {fid}: {n:,} bytes sha256 {rec['sha256'][:16]}...")
    return rec


def cmd_download(workdir: Path, only: str | None) -> int:
    workdir.mkdir(parents=True, exist_ok=True)
    inv = file_inventory()
    log_path = workdir / "downloads.json"
    log = json.loads(log_path.read_text()) if log_path.exists() else {}
    for fid, cfg in inv.items():
        if only and fid != only:
            continue
        rec = download_one(fid, cfg, workdir)
        log[fid] = rec
        log_path.write_text(json.dumps(log, indent=2, sort_keys=True) + "\n")
    # audited-inventory cross-checks
    for fid, (sha, nbytes) in AUDIT_PINS.items():
        if fid in log and (log[fid]["sha256"] != sha or log[fid]["bytes"] != nbytes):
            print(f"WARNING: {fid} differs from the audited 2026-12-22 probe "
                  f"({log[fid]['sha256'][:12]}/{log[fid]['bytes']} vs {sha[:12]}/{nbytes}); "
                  "the source may have been republished - investigate before pinning",
                  file=sys.stderr)
            return 4
    return 0


def cmd_pin(workdir: Path) -> int:
    log = json.loads((workdir / "downloads.json").read_text())
    inv = file_inventory()
    missing = [fid for fid in inv if fid not in log]
    if missing:
        raise SystemExit(f"cannot pin: not yet downloaded: {missing}")
    pins = {"dataset_id": "census-acs5", "pinned_utc": utcnow(),
            "release": RELEASE,
            "notes": [
                "Explicitly scoped NEW product (scope frozen 2026-12-22): 12 Detailed",
                "Tables x component-00 summary levels 010/040/050/140. Not a",
                "reconstruction of any earlier ACS artifact.",
            ],
            "files": {fid: log[fid] for fid in sorted(inv)}}
    (HERE / "sources.json").write_text(json.dumps(pins, indent=2) + "\n")
    print(f"pinned {len(inv)} files into sources.json")
    return 0


def load_pins() -> dict:
    return json.loads((HERE / "sources.json").read_text())


def cmd_check_source() -> int:
    pins = load_pins()
    bad = 0
    for fid, cfg in pins["files"].items():
        req = urllib.request.Request(cfg["url"], method="HEAD")
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                clen = resp.headers.get("Content-Length")
                lm = resp.headers.get("Last-Modified")
        except Exception as e:  # noqa: BLE001
            print(f"{fid}: ERROR {e}")
            bad += 1
            continue
        drift = []
        if clen is not None and int(clen) != cfg["bytes"]:
            drift.append(f"bytes {clen} vs pinned {cfg['bytes']}")
        if lm and cfg.get("http_last_modified") and lm != cfg["http_last_modified"]:
            drift.append(f"last-modified {lm!r} vs pinned {cfg['http_last_modified']!r}")
        print(f"{fid}: {'DRIFT ' + '; '.join(drift) if drift else 'unchanged'}")
        bad += bool(drift)
    return 3 if bad else 0


# ---------------------------------------------------------------------------
# shells / labels
# ---------------------------------------------------------------------------

def read_shells(path: Path) -> dict[str, list[dict]]:
    """Parse the published table shells for the 12 in-scope tables."""
    out: dict[str, list[dict]] = {t: [] for t in TABLES}
    with open(path, encoding="utf-8-sig") as fh:
        header = fh.readline().rstrip("\r\n").split("|")
        if header != ["Table ID", "Line", "Indent", "Unique ID", "Label", "Title",
                      "Universe", "Type"]:
            raise SystemExit(f"unexpected shells header: {header}")
        for line in fh:
            f = line.rstrip("\r\n").split("|")
            if len(f) != 8 or f[0] not in out:
                continue
            out[f[0]].append({"table_id": f[0], "line": float(f[1]), "indent": int(f[2]),
                              "variable": f[3], "label": f[4], "title": f[5],
                              "universe": f[6], "value_type": f[7]})
    for t, rows in out.items():
        if not rows:
            raise SystemExit(f"table {t} not found in shells")
        rows.sort(key=lambda r: r["line"])
    return out


def label_paths(rows: list[dict]) -> None:
    """Add the full hierarchical label (indent chain) to each shell row."""
    stack: list[tuple[int, str]] = []
    for r in rows:
        while stack and stack[-1][0] >= r["indent"]:
            stack.pop()
        path = [s[1] for s in stack] + [r["label"]]
        r["label_path"] = "!!".join(path)
        stack.append((r["indent"], r["label"]))


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------

def q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def est_exprs(col: str) -> tuple[str, str, str, str]:
    """SQL expressions (value, code, annotation, status) for an estimate cell."""
    jams = ", ".join(q(j) for j in JAM_EST)
    val = (f"CASE WHEN {col} IS NULL OR {col} = '' OR {col} IN ({jams}) THEN NULL "
           f"ELSE TRY_CAST({col} AS DOUBLE) END")
    code = f"CASE WHEN {col} IS NULL OR {col} = '' OR {col} IN ({jams}) THEN COALESCE({col}, '') END"
    ann_cases = " ".join(f"WHEN {col} = {q(j)} THEN {q(a)}" for j, (a, _s) in JAM_EST.items())
    ann = f"CASE {ann_cases} WHEN {col} IS NULL OR {col} = '' THEN 'null' END"
    st_cases = " ".join(f"WHEN {col} = {q(j)} THEN {q(s)}" for j, (_a, s) in JAM_EST.items())
    status = f"CASE {st_cases} WHEN {col} IS NULL OR {col} = '' THEN 'null_in_source' ELSE 'published' END"
    return val, code, ann, status


def moe_exprs(col: str) -> tuple[str, str, str, str]:
    jams = ", ".join(q(j) for j in JAM_MOE)
    val = (f"CASE WHEN {col} IS NULL OR {col} = '' OR {col} IN ({jams}) THEN NULL "
           f"ELSE TRY_CAST({col} AS DOUBLE) END")
    code = f"CASE WHEN {col} IS NULL OR {col} = '' OR {col} IN ({jams}) THEN COALESCE({col}, '') END"
    ann_cases = " ".join(f"WHEN {col} = {q(j)} THEN {q(a)}" for j, (a, _s) in JAM_MOE.items())
    ann = f"CASE {ann_cases} WHEN {col} IS NULL OR {col} = '' THEN 'null' END"
    st_cases = " ".join(f"WHEN {col} = {q(j)} THEN {q(s)}" for j, (_a, s) in JAM_MOE.items())
    status = f"CASE {st_cases} WHEN {col} IS NULL OR {col} = '' THEN 'null_in_source' ELSE 'published' END"
    return val, code, ann, status


COUNTY_KINDS = [
    ("Planning Region", "planning_region"), ("City and Borough", "city_and_borough"),
    ("County", "county"), ("Parish", "parish"), ("Borough", "borough"),
    ("Census Area", "census_area"), ("Municipality", "municipality"),
    ("Municipio", "municipio"), ("Island", "island"),
]


def county_kind(first_segment: str, county_fips: str) -> str:
    if "510" <= county_fips <= "899":
        return "independent_city"
    if first_segment == "District of Columbia":
        return "federal_district"
    for suffix, kind in COUNTY_KINDS:
        if first_segment.endswith(suffix):
            return kind
    return "other"


def build(workdir: Path, out: Path, evidence_dir: Path) -> int:
    import duckdb  # noqa: F401  (version pinned in pyproject: 1.5.5)
    from datapond_build.metadata import build_columns_table, ensure_metadata, export_dictionary
    from datapond_build.publish import detect_build_provenance
    from datapond_build.session import connect

    pins = load_pins()
    validation: dict = {"built_at": utcnow(), "dataset_id": "census-acs5",
                        "release": RELEASE, "gates": {}, "per_table": {}, "failures": []}
    failures: list[str] = validation["failures"]

    # ---- GATE A: source identity -------------------------------------------
    gate_a = {}
    for fid, cfg in pins["files"].items():
        p = workdir / cfg["local"]
        if not p.exists():
            raise SystemExit(f"{p} missing; run download")
        if p.stat().st_size != cfg["bytes"] or sha256_file(p) != cfg["sha256"]:
            raise SystemExit(f"GATE A: {fid} differs from the pinned edition")
        gate_a[fid] = {"bytes": cfg["bytes"], "sha256": cfg["sha256"]}
    validation["gates"]["A_source_identity"] = {"files": len(gate_a), "ok": True}
    print(f"GATE A ok: {len(gate_a)} files match the pins")

    # ---- shells --------------------------------------------------------------
    shells = read_shells(workdir / "ACS20245YR_Table_Shells.txt")
    for rows in shells.values():
        label_paths(rows)
    n_vars = {t: len(rows) for t, rows in shells.items()}
    total_vars = sum(n_vars.values())
    if total_vars != TOTAL_VARIABLES:
        raise SystemExit(f"GATE C: shells give {total_vars} variables, expected {TOTAL_VARIABLES} "
                         f"({n_vars})")
    groups = json.loads((workdir / "acs5_2024_groups.json").read_text())
    group_by_id = {g["name"]: g for g in groups["groups"]}
    for t, rows in shells.items():
        gt = group_by_id.get(t, {})
        if gt and gt.get("universe ", gt.get("universe", "")).strip() != rows[0]["universe"].strip():
            failures.append(f"universe mismatch {t}: shells={rows[0]['universe']!r} "
                            f"api={gt.get('universe ')!r}")

    # ---- database -------------------------------------------------------------
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = workdir / "duckdb_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    con = connect(out, fresh=True, memory_limit=DB_MEMORY_LIMIT, threads=DB_THREADS,
                  temp_dir=tmp_dir)

    # ---- geography frame (GATE B) ---------------------------------------------
    geos_path = workdir / "Geos20245YR.txt"
    try:
        geos_path.read_text(encoding="utf-8")
        geo_enc = "utf-8"
    except UnicodeDecodeError:
        geo_enc = "latin-1"
    validation["geo_file_encoding"] = geo_enc
    con.execute(f"""
        CREATE TEMP TABLE geo_all AS
        SELECT * FROM read_csv({q(str(geos_path))}, delim='|', header=true, quote='',
                               all_varchar=true, encoding={q(geo_enc)})""")
    n_geo_all = con.execute("SELECT COUNT(*) FROM geo_all").fetchone()[0]
    sl = ", ".join(q(s) for s in SUMLEVELS)
    con.execute(f"""
        CREATE TABLE geographies AS
        SELECT GEO_ID AS geo_id,
               SUMLEVEL AS sumlevel,
               COMPONENT AS component,
               STUSAB AS stusab,
               NAME AS name,
               CASE WHEN SUMLEVEL IN ('040','050','140') THEN STATE END AS state_fips,
               CASE WHEN SUMLEVEL IN ('050','140') THEN COUNTY END AS county_fips,
               CASE WHEN SUMLEVEL = '140' THEN TRACT END AS tract_code,
               CASE WHEN SUMLEVEL IN ('050','140') THEN STATE || COUNTY END AS county_geoid,
               CASE WHEN SUMLEVEL = '140' THEN STATE || COUNTY || TRACT END AS tract_geoid,
               CAST(NULL AS VARCHAR) AS county_kind,
               (SUMLEVEL = '050' AND STATE = '09') AS is_ct_planning_region,
               (SUMLEVEL = '050' AND COUNTY BETWEEN '510' AND '899') AS is_independent_city
        FROM geo_all
        WHERE COMPONENT = '00' AND SUMLEVEL IN ({sl})
        ORDER BY sumlevel, geo_id""")
    rows = con.execute("""SELECT sumlevel, COUNT(*), COUNT(DISTINCT geo_id)
                          FROM geographies GROUP BY 1 ORDER BY 1""").fetchall()
    frame_counts = {r[0]: r[1] for r in rows}
    gate_b = {"geo_file_rows": n_geo_all, "frame_counts": frame_counts,
              "distinct_total": con.execute(
                  "SELECT COUNT(DISTINCT geo_id) FROM geographies").fetchone()[0]}
    for lvl, want in SUMLEVELS.items():
        if frame_counts.get(lvl) != want:
            failures.append(f"GATE B: sumlevel {lvl} has {frame_counts.get(lvl)} keys, want {want}")
    if gate_b["distinct_total"] != FRAME_KEYS:
        failures.append(f"GATE B: {gate_b['distinct_total']} distinct keys, want {FRAME_KEYS}")
    bad_prefix = con.execute("""
        SELECT COUNT(*) FROM geographies
        WHERE substr(geo_id, 1, 3) != sumlevel OR substr(geo_id, 4, 2) != component
           OR strpos(geo_id, 'US') = 0""").fetchone()[0]
    if bad_prefix:
        failures.append(f"GATE B: {bad_prefix} GEO_IDs inconsistent with sumlevel+component")
    pad = con.execute("""
        SELECT COUNT(*) FROM geographies
        WHERE (sumlevel IN ('040','050','140') AND length(state_fips) != 2)
           OR (sumlevel IN ('050','140') AND length(county_fips) != 3)
           OR (sumlevel = '140' AND length(tract_code) != 6)""").fetchone()[0]
    if pad:
        failures.append(f"GATE B: {pad} rows with unpadded FIPS parts")
    n_states = con.execute(
        "SELECT COUNT(DISTINCT state_fips) FROM geographies WHERE sumlevel='040'").fetchone()[0]
    if n_states != 52:
        failures.append(f"GATE B: {n_states} distinct states at 040, want 52 (50+DC+PR)")
    gate_b["ok"] = not failures
    validation["gates"]["B_geography_frame"] = gate_b
    print(f"GATE B {'ok' if not failures else 'FAIL'}: frame {frame_counts}")

    # county kinds (derived from the published NAME + FIPS convention)
    kinds = {}
    for geo_id, name, cnty in con.execute(
            "SELECT geo_id, name, county_fips FROM geographies WHERE sumlevel='050'").fetchall():
        first = name.rsplit(",", 1)[0].strip() if "," in name else name.strip()
        kinds[geo_id] = county_kind(first, cnty)
    con.executemany("UPDATE geographies SET county_kind = ? WHERE geo_id = ?",
                    [(k, g) for g, k in kinds.items()])
    kind_dist = con.execute("""SELECT county_kind, COUNT(*) FROM geographies
                               WHERE sumlevel='050' GROUP BY 1 ORDER BY 2 DESC""").fetchall()
    validation["county_kind_distribution"] = dict(kind_dist)
    other = dict(kind_dist).get("other", 0)
    if other:
        failures.append(f"county_kind: {other} counties classified 'other'")

    # ---- variables -------------------------------------------------------------
    con.execute("""
        CREATE TABLE variables (
            variable VARCHAR PRIMARY KEY, table_id VARCHAR NOT NULL,
            line DOUBLE NOT NULL, indent INTEGER NOT NULL,
            label VARCHAR NOT NULL, label_path VARCHAR NOT NULL,
            table_title VARCHAR NOT NULL, universe VARCHAR NOT NULL,
            value_type VARCHAR NOT NULL, unit VARCHAR NOT NULL)""")
    con.executemany(
        "INSERT INTO variables VALUES (?,?,?,?,?,?,?,?,?,?)",
        [(r["variable"], r["table_id"], r["line"], r["indent"], r["label"], r["label_path"],
          r["title"], r["universe"], r["value_type"], TABLES[r["table_id"]])
         for t in sorted(TABLES) for r in shells[t]])

    # ---- estimates (GATES C/D/E) ----------------------------------------------
    con.execute("""
        CREATE TABLE estimates (
            period VARCHAR NOT NULL,
            geo_id VARCHAR NOT NULL,
            table_id VARCHAR NOT NULL,
            variable VARCHAR NOT NULL,
            estimate DOUBLE,
            estimate_code VARCHAR,
            estimate_annotation VARCHAR,
            estimate_status VARCHAR NOT NULL,
            moe DOUBLE,
            moe_code VARCHAR,
            moe_annotation VARCHAR,
            moe_status VARCHAR NOT NULL,
            source_file_id VARCHAR NOT NULL)""")

    jam_tokens = set(JAM_EST) | set(JAM_MOE)
    for t in sorted(TABLES):
        fid = t.lower()
        cfg = pins["files"][fid]
        dat = workdir / cfg["local"]
        expect_cols = ["GEO_ID"]
        for r in shells[t]:
            nnn = r["variable"].split("_")[1]
            expect_cols += [f"{t}_E{nnn}", f"{t}_M{nnn}"]
        with open(dat, encoding="ascii", errors="strict") as fh:
            header = fh.readline().rstrip("\r\n").split("|")
        if header != expect_cols:
            raise SystemExit(f"GATE C: {fid} header differs from shells-derived layout: "
                             f"{header[:4]}... vs {expect_cols[:4]}...")
        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE raw AS
            SELECT * FROM read_csv({q(str(dat))}, delim='|', header=true, quote='',
                                   all_varchar=true)""")
        total_rows = con.execute("SELECT COUNT(*) FROM raw").fetchone()[0]
        outside = con.execute(
            "SELECT COUNT(*) FROM raw WHERE GEO_ID NOT IN (SELECT GEO_ID FROM geo_all)"
        ).fetchone()[0]
        if outside:
            failures.append(f"GATE D: {fid} has {outside} GEO_IDs not in the geography file")
        # sentinel sweep: every token must be numeric or documented (GATE E)
        for col in expect_cols[1:]:
            toks = con.execute(f"""
                SELECT DISTINCT "{col}" FROM raw
                WHERE TRY_CAST("{col}" AS DOUBLE) IS NULL
                   OR ("{col}" LIKE '-%' AND TRY_CAST("{col}" AS DOUBLE) <= -222222222)
            """).fetchall()
            for (tok,) in toks:
                if tok not in jam_tokens and tok not in (None, ""):
                    failures.append(f"GATE E: undocumented token {tok!r} in {fid}.{col}")
        # long-form insert for frame keys present in the file
        pieces = []
        for r in shells[t]:
            nnn = r["variable"].split("_")[1]
            e, m = f'"{t}_E{nnn}"', f'"{t}_M{nnn}"'
            ev, ec, ea, es = est_exprs(e)
            mv, mc, ma, ms = moe_exprs(m)
            pieces.append(
                f"SELECT {q(PERIOD)}, GEO_ID, {q(t)}, {q(r['variable'])}, "
                f"{ev}, {ec}, {ea}, {es}, {mv}, {mc}, {ma}, {ms}, {q(fid)} "
                f"FROM raw WHERE GEO_ID IN (SELECT geo_id FROM geographies)")
        con.execute("INSERT INTO estimates " + " UNION ALL ".join(pieces))
        present = con.execute(
            "SELECT COUNT(DISTINCT GEO_ID) FROM raw "
            "WHERE GEO_ID IN (SELECT geo_id FROM geographies)").fetchone()[0]
        # anti-join: frame keys absent from this table's file, materialized
        con.execute(f"""
            INSERT INTO estimates
            SELECT {q(PERIOD)}, g.geo_id, {q(t)}, v.variable,
                   NULL, '(absent row)', 'null', 'geo_absent_from_source_file',
                   NULL, '(absent row)', 'null', 'geo_absent_from_source_file', {q(fid)}
            FROM geographies g CROSS JOIN variables v
            WHERE v.table_id = {q(t)}
              AND g.geo_id NOT IN (SELECT GEO_ID FROM raw)""")
        missing_by_level = dict(con.execute("""
            SELECT g.sumlevel, COUNT(DISTINCT g.geo_id) FROM geographies g
            WHERE g.geo_id NOT IN (SELECT GEO_ID FROM raw) GROUP BY 1""").fetchall())
        validation["per_table"][t] = {
            "dat_rows_total": total_rows, "frame_keys_present": present,
            "frame_keys_missing": FRAME_KEYS - present,
            "missing_by_sumlevel": missing_by_level,
            "variables": n_vars[t]}
        print(f"{t}: {total_rows:,} dat rows, {present:,} frame keys present, "
              f"{FRAME_KEYS - present} missing {missing_by_level}")
    con.execute("DROP TABLE IF EXISTS raw")

    # B19301 audited anti-join anchor
    b19301_missing = validation["per_table"]["B19301"]["frame_keys_missing"]
    if b19301_missing != 56 or validation["per_table"]["B19301"]["missing_by_sumlevel"] != {"140": 56}:
        failures.append(f"GATE D: B19301 anti-join {b19301_missing} "
                        f"({validation['per_table']['B19301']['missing_by_sumlevel']}), "
                        "audited expectation was exactly 56 tracts")

    n_est = con.execute("SELECT COUNT(*) FROM estimates").fetchone()[0]
    want_est = TOTAL_VARIABLES * FRAME_KEYS
    if n_est != want_est:
        failures.append(f"GATE D: estimates has {n_est} rows, want exactly {want_est}")
    dup = con.execute("""SELECT COUNT(*) FROM (
                           SELECT geo_id, variable FROM estimates
                           GROUP BY 1,2 HAVING COUNT(*) > 1)""").fetchone()[0]
    if dup:
        failures.append(f"GATE D: {dup} duplicate (geo_id, variable) pairs")
    xor_bad = con.execute("""
        SELECT COUNT(*) FROM estimates
        WHERE (estimate IS NULL) = (estimate_code IS NULL)
           OR (moe IS NULL) = (moe_code IS NULL)""").fetchone()[0]
    if xor_bad:
        failures.append(f"GATE E: {xor_bad} rows violate value-XOR-code")
    status_dist = con.execute("""
        SELECT estimate_status, moe_status, COUNT(*) FROM estimates
        GROUP BY 1,2 ORDER BY 3 DESC""").fetchall()
    validation["status_distribution"] = [list(r) for r in status_dist]
    validation["gates"]["D_row_accounting"] = {"estimates_rows": n_est, "want": want_est,
                                               "duplicates": dup}
    validation["gates"]["E_sentinels"] = {"xor_violations": xor_bad}
    print(f"GATE D: estimates rows {n_est:,} (want {want_est:,}); dup {dup}")

    # ---- GATE F: national universe vs Puerto Rico -------------------------------
    us_total, states_with_pr, states_wo_pr = con.execute("""
        SELECT
          (SELECT estimate FROM estimates WHERE variable='B01003_001' AND geo_id='0100000US'),
          (SELECT SUM(e.estimate) FROM estimates e JOIN geographies g USING (geo_id)
            WHERE e.variable='B01003_001' AND g.sumlevel='040'),
          (SELECT SUM(e.estimate) FROM estimates e JOIN geographies g USING (geo_id)
            WHERE e.variable='B01003_001' AND g.sumlevel='040' AND g.state_fips != '72')
    """).fetchone()
    gate_f = {"us_010_B01003": us_total, "sum_states_incl_pr": states_with_pr,
              "sum_states_excl_pr": states_wo_pr,
              "us_equals_states_excl_pr": us_total == states_wo_pr,
              "us_equals_states_incl_pr": us_total == states_with_pr}
    if not gate_f["us_equals_states_excl_pr"]:
        failures.append(f"GATE F: US total {us_total} != sum of states excluding PR {states_wo_pr}")
    validation["gates"]["F_national_universe"] = gate_f
    print(f"GATE F: US={us_total:,.0f}; states-PR={states_wo_pr:,.0f}; "
          f"states+PR={states_with_pr:,.0f}")

    # ---- small reference tables -------------------------------------------------
    con.execute("""
        CREATE TABLE sentinel_codes (
            code VARCHAR NOT NULL, annotation VARCHAR NOT NULL,
            applies_to VARCHAR NOT NULL, status VARCHAR NOT NULL,
            meaning VARCHAR NOT NULL, source_url VARCHAR NOT NULL)""")
    src_url = ("https://www.census.gov/data/developers/data-sets/acs-1year/"
               "notes-on-acs-estimate-and-annotation-values.html")
    con.executemany("INSERT INTO sentinel_codes VALUES (?,?,?,?,?,?)",
                    [(c, a, ap, s, m, src_url) for c, a, ap, s, m in SENTINEL_ROWS])

    con.execute("""
        CREATE TABLE acs_tables (
            table_id VARCHAR PRIMARY KEY, title VARCHAR NOT NULL,
            universe VARCHAR NOT NULL, unit VARCHAR NOT NULL,
            n_variables INTEGER NOT NULL, source_file_id VARCHAR NOT NULL,
            dat_rows_total BIGINT NOT NULL, frame_keys_present BIGINT NOT NULL,
            frame_keys_missing BIGINT NOT NULL, missing_by_sumlevel VARCHAR NOT NULL)""")
    con.executemany("INSERT INTO acs_tables VALUES (?,?,?,?,?,?,?,?,?,?)",
                    [(t, shells[t][0]["title"], shells[t][0]["universe"], TABLES[t],
                      n_vars[t], t.lower(),
                      validation["per_table"][t]["dat_rows_total"],
                      validation["per_table"][t]["frame_keys_present"],
                      validation["per_table"][t]["frame_keys_missing"],
                      json.dumps(validation["per_table"][t]["missing_by_sumlevel"]))
                     for t in sorted(TABLES)])

    con.execute("""
        CREATE TABLE sources (
            file_id VARCHAR PRIMARY KEY, role VARCHAR NOT NULL, table_id VARCHAR,
            url VARCHAR NOT NULL, bytes BIGINT NOT NULL, sha256 VARCHAR NOT NULL,
            http_last_modified VARCHAR, retrieved_utc VARCHAR NOT NULL,
            release VARCHAR NOT NULL)""")
    con.executemany("INSERT INTO sources VALUES (?,?,?,?,?,?,?,?,?)",
                    [(fid, c["role"], c.get("table_id"), c["url"], c["bytes"], c["sha256"],
                      c.get("http_last_modified"), c["retrieved_utc"], RELEASE)
                     for fid, c in sorted(pins["files"].items())])

    # ---- views -------------------------------------------------------------------
    con.execute("""
        CREATE VIEW v_estimates_labeled AS
        SELECT e.period, e.geo_id, g.sumlevel, g.name AS geography_name,
               g.state_fips, g.county_geoid, g.tract_geoid,
               e.table_id, t.title AS table_title, t.universe, v.unit,
               e.variable, v.line, v.label_path,
               e.estimate, e.estimate_code, e.estimate_annotation, e.estimate_status,
               e.moe, e.moe_code, e.moe_annotation, e.moe_status,
               e.source_file_id
        FROM estimates e
        JOIN geographies g USING (geo_id)
        JOIN variables v USING (variable)
        JOIN acs_tables t ON t.table_id = e.table_id""")

    # county profile: documented source cells + Census-method derived MOEs.
    # Aggregated-count MOE: sqrt of the sum of squared MOEs (Census approximation;
    # repeated zero-estimate MOEs make it conservative - documented, not repaired).
    # Proportion MOE: sqrt(moe_num^2 - p^2 * moe_den^2) / den, falling back to the
    # ratio form sqrt(moe_num^2 + p^2 * moe_den^2) / den when the radicand is
    # negative (ACS handbook method). Medians are passed through, never averaged.
    age65_m = [f"B01001_{n:03d}" for n in range(20, 26)]
    age65_f = [f"B01001_{n:03d}" for n in range(44, 50)]
    age65 = age65_m + age65_f
    unins = [r["variable"] for r in shells["B27001"]
             if r["label"] == "No health insurance coverage"]
    if len(unins) != 18:
        failures.append(f"B27001 no-coverage cells: {len(unins)} found, expected 18")
    burden = [f"B25070_{n:03d}" for n in range(7, 11)]  # 30-34.9/35-39.9/40-49.9/50+

    def cell(var: str, what: str = "estimate") -> str:
        return f"MAX(CASE WHEN variable = {q(var)} THEN {what} END)"

    def sum_cells(vs: list[str], what: str = "estimate") -> str:
        inlist = ", ".join(q(v) for v in vs)
        return (f"CASE WHEN COUNT(CASE WHEN variable IN ({inlist}) "
                f"AND {what} IS NOT NULL THEN 1 END) = {len(vs)} "
                f"THEN SUM(CASE WHEN variable IN ({inlist}) THEN {what} END) END")

    def moe_agg(vs: list[str]) -> str:
        inlist = ", ".join(q(v) for v in vs)
        return (f"CASE WHEN COUNT(CASE WHEN variable IN ({inlist}) "
                f"AND moe IS NOT NULL THEN 1 END) = {len(vs)} "
                f"THEN sqrt(SUM(CASE WHEN variable IN ({inlist}) THEN moe*moe END)) END")

    def pct(num: str, den: str) -> str:
        return f"CASE WHEN ({den}) > 0 THEN 100.0 * ({num}) / ({den}) END"

    def pct_moe(num: str, moe_num: str, den: str, moe_den: str) -> str:
        p = f"(({num}) / ({den}))"
        rad = f"(({moe_num})*({moe_num}) - {p}*{p}*({moe_den})*({moe_den}))"
        alt = f"(({moe_num})*({moe_num}) + {p}*{p}*({moe_den})*({moe_den}))"
        return (f"CASE WHEN ({den}) > 0 AND ({moe_num}) IS NOT NULL AND ({moe_den}) IS NOT NULL "
                f"AND ({num}) IS NOT NULL THEN "
                f"100.0 * (CASE WHEN {rad} >= 0 THEN sqrt({rad}) ELSE sqrt({alt}) END) / ({den}) "
                f"END")

    derived = {
        "pct_age_65_plus": (sum_cells(age65), moe_agg(age65),
                            cell("B01001_001"), cell("B01001_001", "moe")),
        "poverty_rate_pct": (cell("B17001_002"), cell("B17001_002", "moe"),
                             cell("B17001_001"), cell("B17001_001", "moe")),
        "pct_bachelors_or_higher": (sum_cells([f"B15003_{n:03d}" for n in range(22, 26)]),
                                    moe_agg([f"B15003_{n:03d}" for n in range(22, 26)]),
                                    cell("B15003_001"), cell("B15003_001", "moe")),
        "labor_force_participation_pct": (cell("B23025_002"), cell("B23025_002", "moe"),
                                          cell("B23025_001"), cell("B23025_001", "moe")),
        "unemployment_rate_pct": (cell("B23025_005"), cell("B23025_005", "moe"),
                                  cell("B23025_003"), cell("B23025_003", "moe")),
        "renter_share_pct": (cell("B25003_003"), cell("B25003_003", "moe"),
                             cell("B25003_001"), cell("B25003_001", "moe")),
        "rent_burden_30plus_pct": (sum_cells(burden), moe_agg(burden),
                                   f"({cell('B25070_001')} - {cell('B25070_011')})",
                                   moe_agg(["B25070_001", "B25070_011"])),
        "uninsured_pct": (sum_cells(unins), moe_agg(unins),
                          cell("B27001_001"), cell("B27001_001", "moe")),
    }
    sel = ["g.geo_id", "g.name AS county_name", "g.state_fips", "g.county_fips",
           "g.county_kind", "g.is_ct_planning_region", "g.is_independent_city",
           f"{q(PERIOD)} AS period",
           f'{cell("B01003_001")} AS population',
           f'{cell("B01003_001", "moe")} AS population_moe',
           f'{cell("B19013_001")} AS median_household_income',
           f'{cell("B19013_001", "moe")} AS median_household_income_moe',
           f'{cell("B19301_001")} AS per_capita_income',
           f'{cell("B19301_001", "moe")} AS per_capita_income_moe',
           f'{cell("B25064_001")} AS median_gross_rent',
           f'{cell("B25064_001", "moe")} AS median_gross_rent_moe',
           f'({cell("B25070_001")} - {cell("B25070_011")}) AS rent_burden_denominator',
           f'{cell("B25070_011")} AS rent_not_computed_households']
    for name, (num, moe_num, den, moe_den) in derived.items():
        sel.append(f"{pct(num, den)} AS {name}")
        sel.append(f"{pct_moe(num, moe_num, den, moe_den)} AS {name}_moe")
    con.execute(f"""
        CREATE VIEW v_county_profile AS
        SELECT {', '.join(sel)}
        FROM estimates e JOIN geographies g USING (geo_id)
        WHERE g.sumlevel = '050'
        GROUP BY g.geo_id, g.name, g.state_fips, g.county_fips, g.county_kind,
                 g.is_ct_planning_region, g.is_independent_city""")

    # ---- GATE G: derived-view integrity ------------------------------------------
    n_prof = con.execute("SELECT COUNT(*) FROM v_county_profile").fetchone()[0]
    if n_prof != SUMLEVELS["050"]:
        failures.append(f"GATE G: v_county_profile has {n_prof} rows, want {SUMLEVELS['050']}")
    oob = con.execute(" UNION ALL ".join(
        f"SELECT COUNT(*) FROM v_county_profile WHERE {c} < 0 OR {c} > 100"
        for c in derived))
    oob_total = sum(r[0] for r in oob.fetchall())
    if oob_total:
        failures.append(f"GATE G: {oob_total} out-of-range derived percentages")
    nulls = {c: con.execute(
        f"SELECT COUNT(*) FROM v_county_profile WHERE {c} IS NULL").fetchone()[0]
        for c in list(derived) + ["median_household_income", "per_capita_income",
                                  "median_gross_rent", "population"]}
    validation["gates"]["G_county_profile"] = {"rows": n_prof, "out_of_range": oob_total,
                                               "null_counts": nulls}
    print(f"GATE G: county profile {n_prof} rows; NULL counts {nulls}")

    # ---- metadata / dictionary -----------------------------------------------------
    all_tables = ["estimates", "geographies", "variables", "acs_tables",
                  "sentinel_codes", "sources"]
    descriptions = {
        "estimates": "Long fact table: one row per geography frame key x variable "
                     f"({TOTAL_VARIABLES} variables x {FRAME_KEYS:,} keys, exactly "
                     f"{TOTAL_VARIABLES * FRAME_KEYS:,} rows). estimate + published 90% "
                     "margin of error; jam values are NULL + verbatim code + annotation + "
                     "status (see sentinel_codes); frame keys absent from a source file are "
                     "materialized with status geo_absent_from_source_file.",
        "geographies": "The full geography frame: component-00 summary levels 010/040/050/140 "
                       "of the published Geos20245YR.txt (88,657 keys). Padded FIPS parts are "
                       "derived only at the levels where they are defined; county_kind is "
                       "derived from the published name + FIPS convention (counties, parishes, "
                       "boroughs, census areas, municipios, CT planning regions, independent "
                       "cities, ...).",
        "variables": "Variable dictionary from the published table shells: verbatim label, "
                     "full hierarchical label_path, universe, table title, curated unit.",
        "acs_tables": "One row per Detailed Table: title, universe, unit, variable count and "
                      "the per-table geography coverage accounting (frame keys present / "
                      "missing, by summary level).",
        "sentinel_codes": "Documented ACS jam/annotation values and how this database stores "
                          "them (always NULL + code + status, never zero).",
        "sources": "Pinned identity (URL, SHA-256, bytes, retrieval time) of every source "
                   "file of this release.",
    }
    ensure_metadata(con, descriptions=descriptions,
                    source_url="https://www.census.gov/programs-surveys/acs/data/summary-file.html",
                    license="Public domain (U.S. Census Bureau public-use aggregates)",
                    replace=True)
    build_columns_table(con, tables=all_tables, join_hints={
        "geo_id": "geographies.geo_id",
        "variable": "variables.variable",
        "table_id": "acs_tables.table_id",
        "source_file_id": "sources.file_id",
    })
    export_dictionary(con, HERE / "DICTIONARY.md",
                      title="ACS 2020-2024 5-Year Detailed Tables (explicit 12-table scope) "
                            "— Data Dictionary",
                      intro=[
                          "Twelve ACS 2020-2024 five-year Detailed Tables (B01001, B01003,",
                          "B03002, B15003, B17001, B19013, B19301, B23025, B25003, B25064,",
                          "B25070, B27001) for component-00 summary levels 010 (US), 040",
                          "(states incl. DC & Puerto Rico), 050 (counties), 140 (tracts):",
                          "88,657 geography keys, one row per key x variable in `estimates`.",
                          "",
                          "Every estimate carries its published **90% margin of error**.",
                          "Jam values are preserved distinctly (NULL + verbatim code +",
                          "annotation + status; see `sentinel_codes`): nonpublication,",
                          "not-applicable, insufficient-sample and controlled-estimate are",
                          "never zero and never suppressed silently. Frame keys absent from",
                          "a table's source file appear with status",
                          "`geo_absent_from_source_file` (B19301 lacks exactly 56 tracts).",
                          "The national (010) rows exclude Puerto Rico; Puerto Rico is",
                          "present at 040/050/140 (data collected by the PRCS).",
                          "",
                          "`v_county_profile` derives county indicators from documented",
                          "cells with ACS-handbook MOE formulas (aggregate counts:",
                          "sqrt-sum-of-squares; proportions: the subset-proportion formula",
                          "with ratio fallback). The rent-burden denominator excludes the",
                          "documented 'Not computed' cell (B25070_011). Medians (B19013,",
                          "B19301, B25064) are passed through - never averaged, and their",
                          "MOEs are never summed. The 5-year period is 2020-2024 pooled -",
                          "not a 2024 point-in-time count.",
                      ])

    receipt = detect_build_provenance(
        command="python build_database.py download && python build_database.py build")
    evidence_dir.mkdir(parents=True, exist_ok=True)
    (evidence_dir / "build-receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    (evidence_dir / "validation.json").write_text(
        json.dumps(validation, indent=2, default=str) + "\n")
    con.close()
    if failures:
        print("FAILURES:\n  " + "\n  ".join(failures))
        return 1
    print(f"built {out} ({out.stat().st_size:,} bytes); receipts in {evidence_dir}/")
    return 0


# ---------------------------------------------------------------------------
# spot checks against the live Census API
# ---------------------------------------------------------------------------

CONTROL_BASE = "https://data.census.gov/api/access/data/table"
SPOT_GEOS = [
    "0100000US",             # United States
    "0400000US06",           # California
    "0400000US72",           # Puerto Rico
    "0500000US17031",        # Cook County, IL
    "0500000US09110",        # Capitol Planning Region, CT
    "0500000US72127",        # San Juan Municipio, PR
    "1400000US01001020100",  # a census tract (Autauga County, AL)
]


def cmd_spot_check(db: Path, evidence_dir: Path) -> int:
    """Compare every cell of each table at seven control geographies against
    data.census.gov (the Bureau's own published values, fetched keyless).
    A 403 is recorded per request and the run continues: this build never
    changes client identification to get around an access refusal."""
    import duckdb
    con = duckdb.connect(str(db), read_only=True)
    results = []
    summary = []
    bad = 0
    blocked = 0
    total = 0
    for t in sorted(TABLES):
        for geo_id in SPOT_GEOS:
            url = f"{CONTROL_BASE}?id=ACSDT5Y2024.{t}&g={geo_id}"
            try:
                with urllib.request.urlopen(url, timeout=90) as resp:
                    payload = json.loads(resp.read().decode())
            except urllib.error.HTTPError as e:
                results.append({"table": t, "geo": geo_id, "url": url,
                                "error": f"HTTP {e.code}",
                                "blocked": e.code in (403, 302)})
                blocked += e.code in (403, 302)
                continue
            data = payload["response"]["data"]
            header, row = data[0], data[1]
            assert row[header.index("GEO_ID")] == geo_id
            ours = {v: (est, ecode, moe, mcode) for v, est, ecode, moe, mcode in con.execute(
                "SELECT variable, estimate, estimate_code, moe, moe_code "
                "FROM estimates WHERE geo_id = ? AND table_id = ?", [geo_id, t]).fetchall()}
            geo_bad = 0
            for i, colname in enumerate(header):
                if colname in ("GEO_ID", "NAME") or colname.endswith(("EA", "MA")):
                    continue
                v, suffix = colname[:-1], colname[-1]
                if v not in ours:
                    continue
                est, ecode, moe, mcode = ours[v]
                val, code = (est, ecode) if suffix == "E" else (moe, mcode)
                api_raw = row[i]
                if api_raw is None:
                    ok = val is None
                elif api_raw in JAM_MOE:
                    ok = val is None and code == api_raw
                else:
                    try:
                        ok = val is not None and abs(float(api_raw) - val) < 1e-9
                    except ValueError:
                        ok = False
                total += 1
                if not ok:
                    bad += 1
                    geo_bad += 1
                    results.append({"table": t, "geo": geo_id, "cell": colname,
                                    "control": api_raw, "db_value": val,
                                    "db_code": code, "match": False})
            summary.append({"table": t, "geo": geo_id,
                            "cells_compared": 2 * len(ours), "mismatches": geo_bad})
            time.sleep(0.5)
    # ------- internal aggregation-identity controls (no network needed) -------
    # For additive count tables, the published release is internally controlled:
    # tract rows sum to their county, county rows to their state, and state
    # rows excluding Puerto Rico to the national row. Medians are excluded
    # (never aggregated). Mismatches are recorded, never repaired.
    additive = [t for t in sorted(TABLES) if t not in ("B19013", "B19301", "B25064")]
    agg = {}
    for t in additive:
        v1 = f"{t}_001"
        us_eq, st_bad, cty_bad, cty_n = con.execute("""
            WITH e AS (SELECT g.sumlevel, g.state_fips, g.county_geoid, e.estimate
                       FROM estimates e JOIN geographies g USING (geo_id)
                       WHERE e.variable = ?),
            us AS (SELECT (SELECT estimate FROM e WHERE sumlevel='010') =
                          (SELECT SUM(estimate) FROM e WHERE sumlevel='040'
                            AND state_fips != '72') AS ok),
            st AS (SELECT COUNT(*) AS bad FROM (
                     SELECT s.state_fips FROM
                       (SELECT state_fips, estimate FROM e WHERE sumlevel='040') s
                     JOIN (SELECT state_fips, SUM(estimate) AS tot FROM e
                           WHERE sumlevel='050' GROUP BY 1) c USING (state_fips)
                     WHERE s.estimate != c.tot)),
            ct AS (SELECT COUNT(CASE WHEN c.estimate != t.tot THEN 1 END) AS bad,
                          COUNT(*) AS n FROM
                     (SELECT county_geoid, estimate FROM e WHERE sumlevel='050') c
                   JOIN (SELECT county_geoid, SUM(estimate) AS tot FROM e
                         WHERE sumlevel='140' GROUP BY 1) t USING (county_geoid))
            SELECT us.ok, st.bad, ct.bad, ct.n FROM us, st, ct""", [v1]).fetchone()
        agg[t] = {"variable": v1, "us_equals_states_excl_pr": bool(us_eq),
                  "states_not_equal_county_sum": st_bad,
                  "counties_not_equal_tract_sum": cty_bad,
                  "counties_with_tracts": cty_n}
        print(f"aggregation {t} {v1}: US ok={us_eq}, state mismatches {st_bad}, "
              f"county-vs-tract mismatches {cty_bad}/{cty_n}")

    # pre-captured external control (data.census.gov response retrieved
    # 2026-12-22 UTC with an ordinary curl probe before the build):
    db_us_pop = con.execute(
        "SELECT estimate, moe_code FROM estimates WHERE geo_id='0100000US' "
        "AND variable='B01003_001'").fetchone()
    precaptured = {
        "source": f"{CONTROL_BASE}?id=ACSDT5Y2024.B01003&g=0100000US",
        "retrieved_utc": "2026-12-22T23:59Z (pre-build probe)",
        "control": {"B01003_001E": "334922499", "B01003_001M": "-555555555",
                    "B01003_001MA": "*****"},
        "db": {"estimate": db_us_pop[0], "moe_code": db_us_pop[1]},
        "match": db_us_pop[0] == 334922499.0 and db_us_pop[1] == "-555555555"}

    out = {"checked_utc": utcnow(), "control_source": CONTROL_BASE,
           "note": "every estimate and MOE cell of each table compared at seven "
                   "control geographies (US / CA / PR / Cook IL / CT planning region / "
                   "PR municipio / an AL tract) against data.census.gov; requests the "
                   "server refuses are recorded as blocked, never retried with a "
                   "different client identity",
           "cells_compared": total, "mismatches": bad, "blocked_requests": blocked,
           "per_request": summary, "mismatch_detail": results,
           "aggregation_identity_controls": agg,
           "precaptured_external_control": precaptured}
    evidence_dir.mkdir(parents=True, exist_ok=True)
    (evidence_dir / "control-checks.json").write_text(json.dumps(out, indent=2) + "\n")
    agg_bad = sum(r["states_not_equal_county_sum"] + r["counties_not_equal_tract_sum"]
                  for r in agg.values()) + sum(not r["us_equals_states_excl_pr"]
                                               for r in agg.values())
    print(f"spot-check: external {total - bad}/{total} cells match ({blocked} requests "
          f"blocked); aggregation-identity mismatches {agg_bad}; "
          f"pre-captured US control match={precaptured['match']}")
    con.close()
    return 1 if (bad or agg_bad or not precaptured["match"]) else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    default_workdir = Path(os.environ.get(
        "ACS_WORKDIR", "/home/inason/datapond-scratch/run-20261222-fable/acs/raw"))
    d = sub.add_parser("download")
    d.add_argument("--workdir", type=Path, default=default_workdir)
    d.add_argument("--only")
    p = sub.add_parser("pin")
    p.add_argument("--workdir", type=Path, default=default_workdir)
    b = sub.add_parser("build")
    b.add_argument("--workdir", type=Path, default=default_workdir)
    b.add_argument("--out", type=Path, default=HERE / "data" / "census_acs5.duckdb")
    b.add_argument("--evidence", type=Path, default=HERE / "evidence")
    s = sub.add_parser("spot-check")
    s.add_argument("--db", type=Path, default=HERE / "data" / "census_acs5.duckdb")
    s.add_argument("--evidence", type=Path, default=HERE / "evidence")
    sub.add_parser("check-source")
    a = ap.parse_args(argv)
    if a.cmd == "download":
        return cmd_download(a.workdir, a.only)
    if a.cmd == "pin":
        return cmd_pin(a.workdir)
    if a.cmd == "check-source":
        return cmd_check_source()
    if a.cmd == "spot-check":
        return cmd_spot_check(a.db, a.evidence)
    return build(a.workdir, a.out, a.evidence)


if __name__ == "__main__":
    raise SystemExit(main())
