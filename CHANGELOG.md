# Changelog

## 2026-12-23 — initial release

* ACS 2020-2024 5-Year Detailed Tables, explicitly scoped NEW product (scope
  frozen 2026-12-22): 12 tables (B01001, B01003, B03002, B15003, B17001,
  B19013, B19301, B23025, B25003, B25064, B25070, B27001; 236 variables) ×
  component-00 summary levels 010/040/050/140 (88,657 geography keys).
* `estimates` long table with exactly 236 × 88,657 = 20,923,052 rows: every
  estimate paired with its published 90% MOE; jam values preserved as NULL +
  verbatim code + annotation + status; frame keys absent from a source file
  materialized with status `geo_absent_from_source_file` (B19301: exactly 56
  tracts).
* Geography frame from the published Geos20245YR.txt with derived padded
  FIPS parts only at defined levels and classified county kinds (incl. CT
  planning regions, independent cities via the FIPS 510-899 convention,
  municipios, boroughs, census areas).
* Variable dictionary from the published table shells (verbatim labels +
  hierarchical label paths + universes); per-table coverage accounting in
  `acs_tables`; pinned source identities in `sources`.
* Views: `v_estimates_labeled` (full-detail interface) and
  `v_county_profile` (documented derived indicators with ACS-handbook MOEs;
  rent-burden denominator excludes the documented "Not computed" cell).
* National-universe reconciliation verified (US 010 rows exclude Puerto
  Rico); independent control cells checked against api.census.gov at all
  four summary levels for every table.
* Built with datapond-build 0.1.6 (construction receipt + exact-identity
  publication); DuckDB pinned 1.5.5 so the artifact is readable by the
  released Python and R clients.
