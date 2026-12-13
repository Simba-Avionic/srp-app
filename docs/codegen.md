# Generated from the system definition

srp-app has no per-service code. `system_definition/` (the SOME/IP contract, a submodule) and
`srp_app.json` (what the contract cannot say) are the only inputs. `make generate` turns them into
`generated/system.json` and `desktop/lib/generated/system.g.dart`. Generic backend and UI code
reads those. CI fails when the committed output is stale.

```
system_definition/someip/**.json ─┐
                                   ├─ codegen.definitions ─ codegen.overlay ─ codegen.model ─┬─ generated/system.json ──────────── proxy + api
srp_app.json ──────────────────────┘                                                         └─ desktop/lib/generated/system.g.dart ─ desktop
```

## Modules

| Module | Owns |
| --- | --- |
| `codegen/definitions.py` | Reads `someip/**/*.json` into frozen dataclasses. Every rule below is enforced; errors name the file and the dotted path (rules that span files name the dotted paths involved). Also holds the one primitive type table (struct format and integer range per type) that `check_value` and the backend codec share. |
| `codegen/overlay.py` | Reads `srp_app.json`. Unknown keys are errors. |
| `codegen/model.py` | Manifest dataclasses, `build_manifest`, `dump_manifest`, `load_manifest`, and `check_value(type, value, where)`, the one range check used by the generator and by the backend. |
| `codegen/emit.py` | Renders the Dart model. |
| `codegen/__main__.py` | `python -m codegen [--check] [--definitions DIR] [--overlay FILE] [--out ROOT]`. Exit 0 ok, 1 stale (prints a diff; outputs are compared byte for byte, so CRLF line ends are stale), 2 invalid input (any rule below, unreadable JSON, too deeply nested JSON). |
| `proxy/app/codec.py` | Generic little-endian codec for primitives and flat structs, and `parse_argument(method, body)` for REST input. |
| `proxy/app/service_client.py` | One `ServiceClient` per manifest service: someipy client, last-value cache, `call(method, value)`, the 2.5 s offline check. |
| `api/app.py` | Builds every route, Socket.IO handler, client task and CSV column from the manifest in loops. |
| `desktop/lib/data/system_model.dart` | Hand-written Dart classes the generated file instantiates. |

Deleted: `api/<service>/`, `proxy/app/services/<service>.py` (keep `service_discovery.py`),
`proxy/app/dataclasses/`, `proxy/parsers/`, `proxy/app/pressure.py`, `proxy/app/temperature.py`,
`proxy/app/utils.py`, `NEXT_PORT` in `proxy/app/config.json`, `desktop/lib/generate/`,
`desktop/lib/data/services_config.dart`.

## Definition rules

- JSON, here and in `srp_app.json`: a key given twice in one object is an error, and so are
  `NaN`, `Infinity`, `-Infinity` and a number too large for a float. Every error names the file
  and the dotted path; only rules across services (unique ids, slugs, CSV columns) name just the
  dotted paths, since those can sit in different files.
- Files: every `*.json` under `someip/`, sorted. Top-level keys: `include` (ignored, types resolve
  globally), `package`, `someip`, `data_structure`, `endian` (only `"little"`; anything else is an error).
- Service keys: `service_id` (1 to 0xFFFE), `major_version` (default 1), `minor_version` (default 0,
  unused), `methods`, `events`. Method keys: `id` (0 to 0x7FFF), `desc` (a string), `data_structure`
  with `in` and `out`. Event keys: `id` (0x8000 to 0xFFFE), `desc` (a string), `data_structure` with
  `out`. A missing
  direction is `void`.
- Types: `void`, `bool`, `uint8/16/32/64`, `int8/16/32/64`, `float32/64`, or a struct name.
  A dotted type name resolves to its last part (`srp.apps.X`, `srp.env.X` and
  `srp.platform.sm.X` all mean `X`). Structs are non-empty, flat, ordered `field: primitive` maps.
  A struct name is not a primitive or `void`. The same struct defined identically twice is fine;
  differently is an error. Arrays, strings, enums and
  nested structs are rejected.
- Events: any non-void type. Methods: `in` is void or a primitive (a struct input is rejected
  through the control rules below); `out` is anything.
- Names of services, methods, events, structs and struct fields match `[A-Za-z][A-Za-z0-9_]*`.
  The slug is the lowercase name.
- Unique globally: service name, `service_id`, service slug, and the CSV column
  `<service slug>_<event slug>` (`a_b` + `c` and `a` + `b_c` would both be `a_b_c`). Unique within a
  service: method ids, event ids, and slugs across methods and events together. Unique within a
  struct: field names.
- Reserved service slugs (shadowed by the web build or the backend): `admin`, `save`, `assets`,
  `icons`, `canvaskit`, `docs`, `redoc`. Paths with a dot (`index.html`, `socket.io`, …) cannot
  clash, because a name cannot contain a dot.
- Reserved event slugs (Socket.IO and its event emitter use them): `connect`, `connect_error`,
  `disconnect`, `disconnecting`, `newlistener`, `removelistener`, `connected`, `event_error`.
- Any other key is an error, unless its dotted path is listed in `known_definition_defects`, in
  which case it is ignored. A listed path that no longer exists is an error, so the list shrinks
  when upstream is fixed. Today: `someip.MainService.NewHBStatus` (an event placed outside
  `events`; it stays unsubscribed, as today).
- `eventgroup_id` is the lowest event id of the service. This is the convention every ECU uses.

## Overlay: `srp_app.json`

```json
{
  "known_definition_defects": ["someip.MainService.NewHBStatus"],
  "services": {
    "EngineService": {"methods": {"SetMode": {"control": "buttons", "options": [
      {"label": "DISARM", "value": 1}, {"label": "ARM", "value": 2, "confirm": true},
      {"label": "LAUNCH", "value": 3, "confirm": true}, {"label": "ABORT", "value": 64}]}}},
    "EnvApp": {"events": {"newOxidizerPressEvent": {"divisor": 100, "unit": "bar", "smoothing": 40}}}
  }
}
```

| Key | Meaning | Default |
| --- | --- | --- |
| `client_port_base` | client UDP ports are `client_port_base + index`, services ordered by id, so with 17 services the default uses 10319 to 10335; the last port must be at most 65535 | 10319 |
| method `control` | `send` (void input only), `buttons` (one per option), `text` (input box) | `send` for void input, else `text` |
| method `options` | `label`, `value`, `confirm`; see below | required for `buttons`, forbidden otherwise |
| method `confirm` | ask before sending; for `send` and `text` | false |
| event `divisor` | value = raw / divisor; integer events only (a float from the ECU is already in engineering units) | none |
| event `unit` | shown after the value; numeric events only | none |
| event `smoothing` | UI moving-average window in UI polls, one every 100 ms, so 40 is about 4 s (2 to 10000); numeric events only | none |

Option rules: a `value` must fit the input type, through the same `check_value` the backend uses.
`bool` takes `true`, `false`, `0` or `1`; integer types take integers in range and at most
2^53 − 1 in size (the largest integer the web UI holds exactly); `float32`/`float64` take a finite
number that fits the type. Any integer written as an option value is limited to ±(2^53 − 1),
whatever the input type, including `float32`/`float64`. Values are unique within a method. Labels are
printable ASCII (so Python's and Dart's lowercase agree) and unique after the Dart widget-key
normalisation (lowercase, spaces as `-`), so `Half Open` and `half-open` clash. Labels and units
must not be blank.

Every service, method and event named in the overlay must exist in the definition.

## Manifest: `generated/system.json`

Written with sorted keys, two-space indent, UTF-8, `\n` line ends and a trailing newline, and
without `NaN` or `Infinity` (dumping one is an error). Services by id, methods and events by id.

```json
{
  "system_definition_commit": "89bd9a3…",
  "structs": {"BME280DataStructure": [["temperature", "float32"], ["humidity", "float32"], ["altitude", "float32"]]},
  "services": [{
    "name": "EngineService", "slug": "engineservice", "id": 518, "major_version": 1,
    "client_port": 10323, "eventgroup_id": 32769,
    "methods": [{"name": "SetMode", "slug": "setmode", "id": 2, "in_type": "uint8", "out_type": "bool",
                 "control": "buttons", "confirm": false,
                 "options": [{"label": "DISARM", "value": 1, "confirm": false}]}],
    "events": [{"name": "CurrentMode", "slug": "currentmode", "id": 32769, "type": "uint8",
                "divisor": null, "unit": null, "smoothing": null}]
  }]
}
```

`system_definition_commit` is the submodule's HEAD, with `-dirty` appended when the submodule's
working tree has changes, or `unversioned` for a plain copy or when git is not installed. SOME/IP
instance id is the runtime constant 1. The SOME/IP-SD group, port and interface address are
deployment settings in `proxy/app/settings.py` (environment overrides `config.json`), not part of
the system.

## REST

`POST /<service slug>/<method slug>`, body `{"<method slug>": value}`, `{}` for void.

Input is validated before the ECU is looked up. Anything else is 422 `{"error": "<what is wrong>"}`:

| Input type | Accepted |
| --- | --- |
| integer types | a JSON integer, or a string matching `-?[0-9]+`, within the type's range; never a bool or a float |
| `bool` | JSON `true`/`false`, the integers 0/1, or the strings `"true"`, `"false"`, `"0"`, `"1"` |
| `float32/64` | a JSON number, or a decimal string matching `-?([0-9]+(\.[0-9]*)?\|\.[0-9]+)([eE][-+]?[0-9]+)?` (no `+`, spaces, `_`, `nan` or `inf`), finite and within the type's range; never a bool |
| `void` | an empty body `{}`; any key is an error |
| `control: buttons` | additionally, the value must equal one of the option values |

The body must be an object with exactly the one key. A body that is not JSON, has a key twice,
contains `NaN`/`Infinity`, holds a number too large to convert, or is nested too deeply is invalid
input too (422), never a 500.

Commands sent while an ECU is offline wait up to 2.5 s for it, and reach it in the order they were
sent.

Responses:

| Status | Body | When |
| --- | --- | --- |
| 200 | `{"result": value}` | ECU replied RESPONSE with E_OK; value decoded with `out_type` (`null` for void, a list for structs) |
| 400 | `{"error": "Error in method call", "code": "<ReturnCode name>"}` | ECU replied RESPONSE with another return code |
| 422 | `{"error": "..."}` | invalid input, as above |
| 500 | `{"error": "..."}` | anything unexpected, including a message type other than RESPONSE or ERROR |
| 502 | `{"error": "ECU answered with an error message", "return_code": "<ReturnCode name>"}` | ECU replied with message type ERROR: an upstream failure, not a client error |
| 502 | `{"error": "ECU confirmed, but its reply does not match <out_type>", "sent": true, "payload": "<hex>"}` | ECU replied E_OK but the payload does not decode as `out_type` (wrong length, a bool byte other than 0/1); the command did run |
| 503 | `{"error": "<Service>Manager: ECU not found within 2.5s, command not sent", "sent": false}` | service not offered within 2.5 s |
| 504 | `{"error": "Command sent, but the ECU did not confirm it", "sent": true}` | no reply. someipy also drops replies with application return codes (0x0B and up), so those end here after its timeout. |

`/save/*` endpoints are unchanged.

## Socket.IO

Namespace `/<service slug>`. On connect the server emits `connected`
`{"message": "Connected to <slug> namespace"}` to the client. When the client emits
`<event slug>`, the server emits `<event slug>` `{"event_name": "<event slug>", "response": value}`
back to that client only. Value: `null` before the first event, the scaled number for scalars, a list
of field values in definition order for structs. The value becomes `null` again when an event
payload does not decode (see Wire below), and a float the ECU sends as NaN or infinity is `null`
too. On an exception it emits `event_error` `{"error": "..."}`. Unknown event names get no reply.

## Wire

Little-endian, struct fields packed in definition order. A payload must have exactly the length of
its type, and a `bool` byte must be 0 or 1; anything else is a decode error (an event value becomes
`null`, a method reply gives the 502 above).

## CSV

Columns: `timestamp`, then `<service slug>_<event slug>` for every event, services by id, events by
id. A cell is empty for `null`, else `str(value)` (a struct is a Python list repr, scaled values are
the scaled number). A recording appends to `data.csv` and writes the header only to a new or empty
file. If the existing file's header differs from the current columns (the system changed), that
file is rotated aside and a new `data.csv` is started, so one file never mixes two layouts.

## Desktop

The UI shows every service from `serviceDefinitions`, in id order. Controls come from the model:

- `send`: one SEND button. `text`: an input box (hint = input type) and SEND. `buttons`: one button
  per option, visible text `"<LABEL> (<value>)"`.
- Requests send the value as a string (`"1"`), as today.
- Confirm: a dialog names the service, method and value (`Send an empty value to …` for an empty
  text box); cancel sends nothing.
- Results: the decoded value; `false` shows as `Rejected (false)` in red; a 502 with `"sent": true`
  shows `Sent, reply unreadable`; 503 shows `Not sent (ECU offline)`; 504 shows `Sent, not confirmed`;
  other failures show `Error`.
- Read-only (spectator) mode hides every method control.
- Events show the last value divided by nothing (the backend scales), then `unit` if set, with a
  `smoothing`-sample moving average if set. Scalars are rounded to two decimals; struct fields are shown as
  received, unrounded (a GPS coordinate rounded to two decimals is off by about a kilometre).
- Stable identifiers (tests depend on them): keys `service-card-<Service>`,
  `method-<Service>-<Method>`, `btn-<Service>-<Method>-<suffix>` where suffix is `send` or the
  option label lowercased with spaces as `-`, `input-…`, `result-…`, `event-<Service>-<Event>`,
  `event-value-…`, `event-offline-…`; semantics `Service <Service>`,
  `<Service> <Method> <LABEL>`, `<Service> <Method> result: <r>`, `<Service> <Event>: <v>`.

## nginx

Static files of the web build are served first; every other path goes to the backend
(`try_files $uri $uri/ @backend`), except `/admin`, a Flutter route that gets `index.html`. The reserved slugs above stop a service from being shadowed.
Nothing about nginx is generated.

## CI

- The jobs that need the definition (`python-unit`, the SOME/IP integration job and the web E2E
  job) check out with `submodules: true`, using `SIMBA_REPO_TOKEN`; `.gitmodules` uses https.
  `lint`, the Flutter job and `nginx-validate` do not need it.
- `make generate-check` and the unit tests run in `python-unit`. The integration job also runs the
  wire contract, `pytest tests/contract -m contract`.
- Fork PRs have no token: `python-unit` is skipped for them, and the integration and E2E jobs,
  which depend on it, are skipped with it.
- `ruff` and `mypy` are pinned in `requirements-dev.txt`.
- `regenerate.yml` (on `workflow_dispatch`, a daily schedule and `repository_dispatch`) bumps the
  submodule to upstream master, runs `make generate`, runs the unit tests, and keeps one PR from
  `bot/regenerate` with the bump and the output in a single commit. It pushes only when the content
  differs from `bot/regenerate`, with `--force-with-lease`, and leaves the branch alone if its tip
  has a commit the bot did not both author and commit (an amended bot commit counts as a person's).
  The PR is always a draft: a definition change usually needs re-recorded contract goldens and new
  e2e telemetry expectations, and its description lists those steps. When generation or the unit
  tests fail, the description also shows the error, and the run fails. It needs a token that can trigger workflows
  (`SIMBA_REPO_TOKEN`), because PRs opened with `GITHUB_TOKEN` do not run CI.

## Deliberate contract changes

| Change | Why |
| --- | --- |
| ServoService events `newpressurefeedmainvalveevent`, `newpressurefeedventvalveevent` (Socket.IO and CSV) | names come from the definition |
| SysStatService decodes `SysStatType` as 3 × float32 | definition says float32; today it returns `[0, 0, 192]` |
| FcRadioService gains `setgseoxidizerfillvalve`, `setgsepfsfillvalve` and 3 GSE events | in the definition, missing from the app |
| EnvAppFc board temperatures divided by 10 | same sensors as EnvApp; the test suite marks raw a bug |
| CSV has a column for every event, ordered by id | built from the definition |
| Invalid input is 422 `{"error"}` before the ECU lookup, not 500 with Python text or a coerced send | `1.9`, `true`, `"+3"` no longer open a valve |
| Buttons-controlled methods reject values that are not an option | a valve cannot get `7` |
| An ECU ERROR message is 502 with `return_code`, not 500; an undecodable E_OK reply is 502 with `"sent": true`, not 500 | the command may have run; the operator must know |
| A bool byte other than 0/1, or a payload of the wrong length, is a decode error, not `true` or a truncated read | no silent misreads |
| A CSV with a different header is rotated, not appended to | one layout per file |
| Client UDP ports are `client_port_base + index` by service id (10319 to 10335 for today's 17 services) | no hand-kept counter |
| Event text includes the unit (`EnvApp newOxidizerPressEvent: 1.75 bar`); struct events read `field: value, …` | readable values |
| The UI shows all 17 services and confirms ARM, LAUNCH, StartPrime, both parachute commands and MainService.setMode | definition-driven; safety |
