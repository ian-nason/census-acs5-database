"""Acceptance tests for the built census_acs5.duckdb (skipped if absent),
plus pure-function tests for the parsing helpers."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

import build_database as bd

DB = Path(__file__).resolve().parents[1] / "data" / "census_acs5.duckdb"


# ---------------------------------------------------------------------------
# pure helpers
# ---------------------------------------------------------------------------

def test_county_kind_rules():
    assert bd.county_kind("Autauga County", "001") == "county"
    assert bd.county_kind("Acadia Parish", "001") == "parish"
    assert bd.county_kind("Capitol Planning Region", "110") == "planning_region"
    assert bd.county_kind("Baltimore city", "510") == "independent_city"
    assert bd.county_kind("Carson City", "510") == "independent_city"
    assert bd.county_kind("Adjuntas Municipio", "001") == "municipio"
    assert bd.county_kind("District of Columbia", "001") == "federal_district"
    assert bd.county_kind("Juneau City and Borough", "110") == "city_and_borough"
    assert bd.county_kind("Valdez-Cordova Census Area", "261") == "census_area"
    assert bd.county_kind("Anchorage Municipality", "020") == "municipality"


def test_label_paths():
    rows = [
        {"indent": 0, "label": "Total:"},
        {"indent": 1, "label": "Male:"},
        {"indent": 2, "label": "Under 5 years"},
        {"indent": 1, "label": "Female:"},
        {"indent": 2, "label": "Under 5 years"},
    ]
    bd.label_paths(rows)
    assert rows[2]["label_path"] == "Total:!!Male:!!Under 5 years"
    assert rows[4]["label_path"] == "Total:!!Female:!!Under 5 years"


def test_jam_sets_documented():
    assert set(bd.JAM_EST) <= set(bd.JAM_MOE)
    codes = {r[0] for r in bd.SENTINEL_ROWS}
    assert set(bd.JAM_MOE) <= codes


# ---------------------------------------------------------------------------
# built database
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def con():
    if not DB.exists():
        pytest.skip("database not built")
    import duckdb
    c = duckdb.connect(str(DB), read_only=True)
    yield c
    c.close()


def test_frame_counts(con):
    got = dict(con.execute(
        "SELECT sumlevel, COUNT(*) FROM geographies GROUP BY 1").fetchall())
    assert got == {"010": 1, "040": 52, "050": 3222, "140": 85382}


def test_exact_row_accounting(con):
    assert con.execute("SELECT COUNT(*) FROM estimates").fetchone()[0] == 236 * 88657
    assert con.execute("SELECT COUNT(*) FROM variables").fetchone()[0] == 236
    dup = con.execute("""SELECT COUNT(*) FROM (SELECT geo_id, variable FROM estimates
                         GROUP BY 1,2 HAVING COUNT(*)>1)""").fetchone()[0]
    assert dup == 0


def test_b19301_absent_tracts(con):
    rows = con.execute("""
        SELECT g.sumlevel, COUNT(*) FROM estimates e JOIN geographies g USING (geo_id)
        WHERE e.table_id='B19301' AND e.estimate_status='geo_absent_from_source_file'
        GROUP BY 1""").fetchall()
    assert rows == [("140", 56)]


def test_value_xor_code(con):
    bad = con.execute("""SELECT COUNT(*) FROM estimates
        WHERE (estimate IS NULL) = (estimate_code IS NULL)
           OR (moe IS NULL) = (moe_code IS NULL)""").fetchone()[0]
    assert bad == 0


def test_sentinels_never_zero(con):
    bad = con.execute("""SELECT COUNT(*) FROM estimates
        WHERE estimate_code IN ('-666666666','-999999999','-888888888')
          AND estimate IS NOT NULL""").fetchone()[0]
    assert bad == 0
    controlled_zeroed = con.execute("""SELECT COUNT(*) FROM estimates
        WHERE moe_code = '-555555555' AND moe IS NOT NULL""").fetchone()[0]
    assert controlled_zeroed == 0


def test_us_excludes_pr(con):
    us, ex_pr = con.execute("""
        SELECT
          (SELECT estimate FROM estimates WHERE variable='B01003_001'
            AND geo_id='0100000US'),
          (SELECT SUM(e.estimate) FROM estimates e JOIN geographies g USING (geo_id)
            WHERE e.variable='B01003_001' AND g.sumlevel='040'
              AND g.state_fips != '72')""").fetchone()
    assert us == ex_pr


def test_county_profile_shape(con):
    assert con.execute("SELECT COUNT(*) FROM v_county_profile").fetchone()[0] == 3222
    oob = con.execute("""SELECT COUNT(*) FROM v_county_profile
        WHERE poverty_rate_pct NOT BETWEEN 0 AND 100
           OR rent_burden_30plus_pct NOT BETWEEN 0 AND 100
           OR uninsured_pct NOT BETWEEN 0 AND 100""").fetchone()[0]
    assert oob == 0


def test_rent_burden_denominator_excludes_not_computed(con):
    row = con.execute("""
        WITH c AS (SELECT geo_id,
                 MAX(CASE WHEN variable='B25070_001' THEN estimate END) AS total,
                 MAX(CASE WHEN variable='B25070_011' THEN estimate END) AS nc
             FROM estimates WHERE geo_id='0500000US17031' GROUP BY 1)
        SELECT c.total, c.nc, p.rent_burden_denominator
        FROM c JOIN v_county_profile p USING (geo_id)""").fetchone()
    total, nc, den = row
    assert den == total - nc


def test_proportion_moe_formula(con):
    # recompute one county's poverty-rate MOE with the handbook formula
    r = con.execute("""
        WITH c AS (SELECT geo_id,
                 MAX(CASE WHEN variable='B17001_002' THEN estimate END) AS num,
                 MAX(CASE WHEN variable='B17001_002' THEN moe END) AS mnum,
                 MAX(CASE WHEN variable='B17001_001' THEN estimate END) AS den,
                 MAX(CASE WHEN variable='B17001_001' THEN moe END) AS mden
             FROM estimates WHERE geo_id='0500000US17031' GROUP BY 1)
        SELECT c.num, c.mnum, c.den, c.mden, p.poverty_rate_pct, p.poverty_rate_pct_moe
        FROM c JOIN v_county_profile p USING (geo_id)""").fetchone()
    num, mnum, den, mden, pctv, pct_moe = r
    p = num / den
    rad = mnum * mnum - p * p * mden * mden
    expect = 100.0 * (math.sqrt(rad) if rad >= 0 else math.sqrt(
        mnum * mnum + p * p * mden * mden)) / den
    assert abs(pctv - 100.0 * p) < 1e-9
    assert abs(pct_moe - expect) < 1e-9


def test_geography_fips_levels(con):
    bad = con.execute("""SELECT COUNT(*) FROM geographies
        WHERE (sumlevel='010' AND state_fips IS NOT NULL)
           OR (sumlevel='040' AND county_fips IS NOT NULL)
           OR (sumlevel IN ('040','050') AND tract_code IS NOT NULL)
           OR (sumlevel='140' AND length(tract_geoid) != 11)""").fetchone()[0]
    assert bad == 0
