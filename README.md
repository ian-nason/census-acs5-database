# census-acs5-database

Build a typed DuckDB database from twelve Detailed Tables of the
**2020-2024 American Community Survey 5-Year estimates** (the Census
Bureau's table-based Summary File, 2024 vintage — the current five-year
edition), on an explicitly scoped geography frame: component-00 summary
levels **010 (United States), 040 (52 states incl. DC & Puerto Rico),
050 (3,222 counties and county equivalents), 140 (85,382 census tracts)**
— 88,657 geography keys.

Published database: https://huggingface.co/datasets/Nason/census-acs5-database

The tables: B01001 sex by age, B01003 total population, B03002 Hispanic or
Latino origin by race, B15003 educational attainment (25+), B17001 poverty
status, B19013 median household income, B19301 per capita income, B23025
employment status (16+), B25003 tenure, B25064 median gross rent, B25070
gross rent as a percentage of household income, B27001 health insurance
coverage — 236 variables, each estimate paired with its published **90%
margin of error**.

**Scope.** This product is these 12 tables and 4 summary levels only (scope
frozen 2026-12-22). It is not the complete ACS release: block groups,
places, metro areas and the other ~1,186 Detailed Tables are out of scope.
The 2021-2025 five-year edition is announced for January 2027.

## Semantics handled explicitly

* **Jam values are data.** `-666666666` (not computed), `-999999999`
  (insufficient sample), `-888888888` (not applicable), `-222222222` /
  `-333333333` / `-555555555` (MOE not computed / open-ended median /
  controlled estimate) are stored as NULL + verbatim code + annotation +
  status (`sentinel_codes` documents each). Nonpublication ≠ zero ≠
  suppression ≠ published missing.
* **The frame is never shrunk.** Geography keys absent from a table's
  published file are materialized with status `geo_absent_from_source_file`
  (B19301 lacks exactly 56 tracts); `estimates` always has exactly
  236 × 88,657 = 20,923,052 rows.
* **National universe.** The 010 United States rows exclude Puerto Rico
  (verified: US B01003 equals the state sum excluding PR); PR is present at
  040/050/140 via the Puerto Rico Community Survey.
* **Geography kinds.** Counties are classified (county, parish, borough,
  census area, municipality, municipio, Connecticut planning region,
  independent city, federal district) from the published names + the FIPS
  510-899 independent-city convention; padded FIPS parts are derived only at
  the levels where they are defined.
* **Medians are never averaged**; derived county indicators in
  `v_county_profile` use the ACS-handbook MOE formulas (aggregate counts:
  square root of summed squared MOEs; proportions: the subset-proportion
  formula with the ratio fallback). The rent-burden denominator excludes the
  documented "Not computed" cell (B25070_011).

## Layout

| File | Purpose |
|------|---------|
| `build_database.py` | download / pin / build / spot-check / check-source; all QA gates |
| `sources.json` | pinned identities (URL, SHA-256, bytes, HTTP headers, retrieval UTC) of the 12 data files + geography + documentation |
| `card.yaml` | Hugging Face dataset card spec (datapond-build 0.1.6) |
| `tests/test_build.py` | acceptance tests against the built database |
| `evidence/` | validation receipt, build receipt, control-cell checks, release manifest |
| `DICTIONARY.md` | generated data dictionary |

## Build

```bash
python3 build_database.py download   # 12 .dat files + geography + shells (~0.9 GB)
python3 build_database.py pin        # write sources.json from the download log
python3 build_database.py build      # all gates; writes data/census_acs5.duckdb
python3 build_database.py spot-check # compare control cells to api.census.gov
python3 -m pytest tests/ -q
```

Gates (hard-fail): source identity (SHA-256), geography frame counts
(1/52/3,222/85,382), header-vs-shells structure per table, exact row
accounting (20,923,052), documented-sentinel discipline (value XOR code),
national-universe reconciliation, derived-view integrity, and aggregation
identities (tract->county->state->US) for every additive table. `spot-check`
also attempts cell-level comparison against data.census.gov at seven control
geographies; a request the server refuses is recorded as blocked, never
retried with a different client identity (at build time data.census.gov
refused this builder's client, so the external record is one pre-captured
US control cell plus the blocked-request log in
`evidence/control-checks.json`).

## Source anomalies (documented, not repaired)

* **Suffolk County, NY tract omission.** The release's own geography file
  (Geos20245YR.txt) lists 371 census tracts for Suffolk County, NY (36103),
  while the Bureau's 2024 national gazetteer lists 385; the 14 missing
  GEO_IDs are recorded in `evidence/suffolk-tract-anomaly.json`. In every
  table, Suffolk County tract estimates therefore sum to less than the
  published county row (B01003: 1,452,567 vs 1,530,146). Every other county
  reconciles exactly (verified for the total variable of all nine additive
  tables: 3,221/3,222 counties exact, states exact, US exact). The frame here
  is the published summary-file geography, verbatim.
* **56 tracts without B19301.** The per-capita-income file omits 56 tracts
  (across 44 counties, mostly 98xx special-use tracts: airports, prisons,
  parks). They are materialized with status `geo_absent_from_source_file` —
  absent-from-source, not zero and not suppression.

## Source freshness

`python3 build_database.py check-source` sends HEAD requests only and
reports drift against the pins. These files are a fixed release; the next
distinct edition is the 2021-2025 five-year release (announced January
2027), which would be a new pin set, not an in-place update. No scheduler is
installed by design.

## Rights

U.S. Census Bureau public-use aggregate data (U.S. government work, public
domain). Cite the U.S. Census Bureau per
https://www.census.gov/about/policies/citation.html. Estimates are subject
to ACS sampling and nonsampling error; published 90% margins of error
accompany every estimate.
