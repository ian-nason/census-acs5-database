# ACS 2020-2024 5-Year Detailed Tables (explicit 12-table scope) — Data Dictionary

Twelve ACS 2020-2024 five-year Detailed Tables (B01001, B01003,
B03002, B15003, B17001, B19013, B19301, B23025, B25003, B25064,
B25070, B27001) for component-00 summary levels 010 (US), 040
(states incl. DC & Puerto Rico), 050 (counties), 140 (tracts):
88,657 geography keys, one row per key x variable in `estimates`.

Every estimate carries its published **90% margin of error**.
Jam values are preserved distinctly (NULL + verbatim code +
annotation + status; see `sentinel_codes`): nonpublication,
not-applicable, insufficient-sample and controlled-estimate are
never zero and never suppressed silently. Frame keys absent from
a table's source file appear with status
`geo_absent_from_source_file` (B19301 lacks exactly 56 tracts).
The national (010) rows exclude Puerto Rico; Puerto Rico is
present at 040/050/140 (data collected by the PRCS).

`v_county_profile` derives county indicators from documented
cells with ACS-handbook MOE formulas (aggregate counts:
sqrt-sum-of-squares; proportions: the subset-proportion formula
with ratio fallback). The rent-burden denominator excludes the
documented 'Not computed' cell (B25070_011). Medians (B19013,
B19301, B25064) are passed through - never averaged, and their
MOEs are never summed. The 5-year period is 2020-2024 pooled -
not a 2024 point-in-time count.

## acs_tables

One row per Detailed Table: title, universe, unit, variable count and the per-table geography coverage accounting (frame keys present / missing, by summary level).

Rows: 12

| Column | Type | Nulls | Example | Join |
|--------|------|-------|---------|------|
| table_id | VARCHAR | 0.0% | B01001 | acs_tables.table_id |
| title | VARCHAR | 0.0% | Educational Attainment for the Population 25 Years and Over |  |
| universe | VARCHAR | 0.0% | Civilian noninstitutionalized population |  |
| unit | VARCHAR | 0.0% | 2024 inflation-adjusted US dollars |  |
| n_variables | INTEGER | 0.0% | 1 |  |
| source_file_id | VARCHAR | 0.0% | b01001 | sources.file_id |
| dat_rows_total | BIGINT | 0.0% | 299181 |  |
| frame_keys_present | BIGINT | 0.0% | 88601 |  |
| frame_keys_missing | BIGINT | 0.0% | 0 |  |
| missing_by_sumlevel | VARCHAR | 0.0% | {"140": 56} |  |

## estimates

Long fact table: one row per geography frame key x variable (236 variables x 88,657 keys, exactly 20,923,052 rows). estimate + published 90% margin of error; jam values are NULL + verbatim code + annotation + status (see sentinel_codes); frame keys absent from a source file are materialized with status geo_absent_from_source_file.

Rows: 20,923,052

| Column | Type | Nulls | Example | Join |
|--------|------|-------|---------|------|
| period | VARCHAR | 0.0% | 2020-2024 |  |
| geo_id | VARCHAR | 0.0% | 0100000US | geographies.geo_id |
| table_id | VARCHAR | 0.0% | B01001 | acs_tables.table_id |
| variable | VARCHAR | 0.0% | B01001_001 | variables.variable |
| estimate | DOUBLE | 0.0% | 0.0 |  |
| estimate_code | VARCHAR | 100.0% | (absent row) |  |
| estimate_annotation | VARCHAR | 100.0% | - |  |
| estimate_status | VARCHAR | 0.0% | geo_absent_from_source_file |  |
| moe | DOUBLE | 0.1% | 1.0 |  |
| moe_code | VARCHAR | 99.9% | (absent row) |  |
| moe_annotation | VARCHAR | 99.9% | ** |  |
| moe_status | VARCHAR | 0.0% | controlled_estimate |  |
| source_file_id | VARCHAR | 0.0% | b01001 | sources.file_id |

## geographies

The full geography frame: component-00 summary levels 010/040/050/140 of the published Geos20245YR.txt (88,657 keys). Padded FIPS parts are derived only at the levels where they are defined; county_kind is derived from the published name + FIPS convention (counties, parishes, boroughs, census areas, municipios, CT planning regions, independent cities, ...).

Rows: 88,657

| Column | Type | Nulls | Example | Join |
|--------|------|-------|---------|------|
| geo_id | VARCHAR | 0.0% | 0100000US | geographies.geo_id |
| sumlevel | VARCHAR | 0.0% | 010 |  |
| component | VARCHAR | 0.0% | 00 |  |
| stusab | VARCHAR | 0.0% | AK |  |
| name | VARCHAR | 0.0% | Abbeville County, South Carolina |  |
| state_fips | VARCHAR | 0.0% | 01 |  |
| county_fips | VARCHAR | 0.1% | 001 |  |
| tract_code | VARCHAR | 3.7% | 000100 |  |
| county_geoid | VARCHAR | 0.1% | 01001 |  |
| tract_geoid | VARCHAR | 3.7% | 01001020100 |  |
| county_kind | VARCHAR | 96.4% | borough |  |
| is_ct_planning_region | BOOLEAN | 0.0% | false |  |
| is_independent_city | BOOLEAN | 0.0% | false |  |

## sentinel_codes

Documented ACS jam/annotation values and how this database stores them (always NULL + code + status, never zero).

Rows: 8

| Column | Type | Nulls | Example | Join |
|--------|------|-------|---------|------|
| code | VARCHAR | 0.0% |  |  |
| annotation | VARCHAR | 0.0% | (X) |  |
| applies_to | VARCHAR | 0.0% | estimate or margin of error |  |
| status | VARCHAR | 0.0% | controlled_estimate |  |
| meaning | VARCHAR | 0.0% | A margin of error is not appropriate because the corresponding estimate is co... |  |
| source_url | VARCHAR | 0.0% | https://www.census.gov/data/developers/data-sets/acs-1year/notes-on-acs-estim... |  |

## sources

Pinned identity (URL, SHA-256, bytes, retrieval time) of every source file of this release.

Rows: 16

| Column | Type | Nulls | Example | Join |
|--------|------|-------|---------|------|
| file_id | VARCHAR | 0.0% | api_groups |  |
| role | VARCHAR | 0.0% | data |  |
| table_id | VARCHAR | 25.0% | B01001 | acs_tables.table_id |
| url | VARCHAR | 0.0% | https://api.census.gov/data/2024/acs/acs5/groups.json |  |
| bytes | BIGINT | 0.0% | 118607125 |  |
| sha256 | VARCHAR | 0.0% | 1637b18a96881b81e050df1cd3d5ac38a33208b9b69b40e1dbeb3c4e13718f0e |  |
| http_last_modified | VARCHAR | 6.2% | Thu, 22 Jan 2026 12:15:03 GMT |  |
| retrieved_utc | VARCHAR | 0.0% | 2026-12-22T23:39:10Z |  |
| release | VARCHAR | 0.0% | ACS 2020-2024 5-Year Detailed Tables (table-based Summary File, 2024 vintage) |  |

## variables

Variable dictionary from the published table shells: verbatim label, full hierarchical label_path, universe, table title, curated unit.

Rows: 236

| Column | Type | Nulls | Example | Join |
|--------|------|-------|---------|------|
| variable | VARCHAR | 0.0% | B01001_001 | variables.variable |
| table_id | VARCHAR | 0.0% | B01001 | acs_tables.table_id |
| line | DOUBLE | 0.0% | 1.0 |  |
| indent | INTEGER | 0.0% | 0 |  |
| label | VARCHAR | 0.0% | 10 to 14 years |  |
| label_path | VARCHAR | 0.0% | Median gross rent |  |
| table_title | VARCHAR | 0.0% | Educational Attainment for the Population 25 Years and Over |  |
| universe | VARCHAR | 0.0% | Civilian noninstitutionalized population |  |
| value_type | VARCHAR | 0.0% | int |  |
| unit | VARCHAR | 0.0% | 2024 inflation-adjusted US dollars |  |
