# The experiment record (schema version 1)

A record is a directory under the records root:

```
<root>/<qpu>/<YYYYMMDD>/<record_id>-<slug>/
  manifest.json            this document; written last, a record exists only once it does
  raw/                     datasets as acquired: <name>.h5 (netCDF4, zlib) or <name>.npz (compressed)
  processed/               fitted / derived datasets, fit results
  results/results.json     {"columns": [...], "rows": [...]}      results/results.csv  the same table
  figures/                 <name>.png (+ <name>.svg) | <name>.plotly.json (+ <name>.png when kaleido is installed)
  platform/                platform / device description at the time of the experiment (large JSON/YAML gzipped)
  updates.json             the parameter updates the experiment made
  native/                  optional copies of small native metadata files (meta.json, action.yml, node.json)
```

* `<qpu>` is the dashboard's QPU name (slugged), `<YYYYMMDD>` the start day in the lab's time zone.
* `<record_id>` is the Quantify TUID when the stack has one, otherwise `YYYYmmDD-HHMMSS-fff-xxxxxx`
  derived from the start time and a deterministic 6-hex suffix (publishing the same experiment twice
  gives the same id). `<slug>` is the experiment name made file-system safe.
* The dashboard is told `{"path": "<qpu>/<YYYYMMDD>/<record_id>-<slug>"}` relative to the root it mounts.

## manifest.json

| field | type | meaning |
|---|---|---|
| `schema_version` | int | `1` |
| `id` | str | the record id (= dashboard `experiment_id`) |
| `stack` | str | `quantify`, `qibocal`, `qualibrate`, or anything a generic producer chooses |
| `stack_versions` | {str: str} | package versions, best effort |
| `adapter` | str? | the adapter that built the record (null when built directly) |
| `name`, `description` | str, str? | experiment name (`T1 experiment q0`) and free text |
| `qpu` | str | dashboard QPU name or id |
| `targets` | [str] | normalised element ids: `q0`, `q0_q1`, `f0` |
| `status` | enum | `success`, `failed`, `partial`, `unknown` |
| `error` | str? | error message when it failed |
| `started_at`, `finished_at` | ISO-8601 UTC `…Z`? | run times; `duration_s` derived |
| `author`, `tags` | str?, [str] | |
| `parameters` | object | the experiment's input parameters (JSON-safe) |
| `native` | `{id, path, extra}`? | the stack's own id and folder (informational) |
| `location` | `{root, path}` | where the record was written; `path` is relative to the root |
| `files` | [FileEntry] | every artifact; **the allow-list of what a server may serve** |
| `results` | `{path, n_rows}`? | the results table |
| `updates` | `{path, n, attribution}`? | the updates file; attribution ∈ `explicit, connector, diff, task, run, none` |
| `warnings` | [str] | anything the producer could not do (e.g. no PNG without kaleido) |
| `created_at`, `persisted_by` | ISO, str | when / by which nokhada_records version the manifest was written |
| `extra` | object | stack-specific additions; `extra.provisional: true` marks a record written while its run was still open (no parameter updates yet): the complete record of the same experiment replaces it in place, keeping its figures |

`FileEntry = {path, role, media_type, size, sha256, title?, target?, alt{}}` with
`role ∈ raw, processed, figure, platform, results, updates, native, other`. `alt` maps alternate
representations of the same artifact: `{"svg": "figures/x.svg"}` or `{"plotly": "figures/x.plotly.json"}`.

Values that are not valid JSON are normalised before writing: `NaN`/`inf` become `null`, uncertain
values become `{"value", "error"}`, complex numbers `{"re", "im"}`.

## results/results.json

```json
{"columns": ["element_id", "quantity", "value", "error", "unit", "kind"],
 "rows": [{"element_id": "q0", "quantity": "t1", "value": 1.41e-05, "error": 5e-07, "unit": "s", "kind": "qoi"}]}
```

`kind` is `qoi` (a quantity of interest), `fit` (a fit parameter) or `result` (anything else).
`element_id` is `""` for chip-level quantities.

## updates.json

```json
[{"element_id": "q0", "parameter_name": "qoi.t1", "native_name": "T1", "value": 1.41e-05, "previous": 1.39e-05,
  "unit": "s", "confidence": null}]
```

`parameter_name` is the dashboard's canonical name (`qoi.t1`, `clock_freqs.f01`, `rxy.amp180`, …) or
`null` when the native name has no mapping; only mapped updates are pushed as telemetry (unless the
caller asks for pass-through). The telemetry batch carries `experiment_id = id` and
`time_tag = finished_at`, so repeating a push is a no-op on the dashboard.

`previous` is the value before the experiment: the stack's own (platform diff, `state_updates`) or,
when the stack did not record it, the dashboard's state as of `started_at`, looked up when the record is
published. The dashboard's experiment viewer makes the same lookup for records that still lack it
(`previous_source: "dashboard"` in its API response).

## Machine-readable schema

`nokhada-records schema` prints the JSON Schema; a copy lives at `src/nokhada_records/schema/experiment_record.v1.json`
and in the dashboard repository (`backend/schema/experiment_record.v1.json`).
