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
| `codegen/definitions.py` | Reads `someip/**/*.json` into frozen dataclasses. Every rule below is enforced; every error is a `DefinitionError` naming the file and the dotted path (a clash between two services names both). Also has `read_json` and `check_keys`, shared with the overlay reader, and the one primitive type table (struct format and integer range per type) that `check_value` and the backend codec share. |
| `codegen/overlay.py` | Reads `srp_app.json`. Unknown keys are errors. Holds the control names `CONTROL_SEND`, `CONTROL_TEXT`, `CONTROL_BUTTONS`, `CONTROL_FORM`. |
| `codegen/model.py` | Manifest dataclasses, `build_manifest`, `dump_manifest`, `load_manifest`, and `check_value(type_name, value, where) -> None`, the one range check used by the generator and by the backend; it raises `ValueError` with a message starting with `where`. Also `MANIFEST_PATH`, `MANIFEST_RELATIVE_PATH` and `DART_RELATIVE_PATH`. |
| `codegen/emit.py` | Renders the Dart model, one `MethodDef` field, `EventDef`, `OptionDef` or `FieldDef` per line with trailing commas, so a regenerate diff shows exactly what changed. `inFields` and `resultFields` are written only for struct inputs and struct results, so a definition without them renders as it did before they existed. |
| `codegen/__main__.py` | `python -m codegen [--check] [--definitions DIR] [--overlay FILE] [--out ROOT]`. Exit 0 ok, 1 stale (prints a diff; outputs are compared byte for byte, so CRLF line ends are stale), 2 invalid input (any rule below, unreadable JSON, too deeply nested JSON). |
| `proxy/app/codec.py` | Generic little-endian codec for primitives and flat structs with fixed-length array fields, and `Codec.parse_argument(method, body)` for REST input. |
| `proxy/app/service_client.py` | One `ServiceClient` per manifest service: someipy client, last-value cache, `call(method, value)`, the 2.5 s offline check. |
| `api/app.py` | Builds every route, Socket.IO handler, client task and CSV column from the manifest in loops. |
| `desktop/lib/data/system_model.dart` | Hand-written Dart classes the generated file instantiates. |

## Definition rules

- JSON, here and in `srp_app.json`: a key given twice in one object is an error, and so are
  `NaN`, `Infinity`, `-Infinity` and a number too large for a float. Every error names the file
  and the dotted path; a clash between two services (id, slug, CSV column) names both files.
  No definition files at all points at `git submodule update --init`.
- Files: every `*.json` under `someip/`, sorted. Top-level keys: `include` (ignored, types resolve
  globally), `package`, `someip`, `data_structure`, `endian` (only `"little"`; anything else is an error).
- Service keys: `service_id` (1 to 0xFFFE), `major_version` (default 1), `minor_version` (default 0,
  validated only: the backend accepts an ECU offering any minor version of the major version, because
  minor versions are backward compatible), `methods`, `events`. Method keys: `id` (0 to 0x7FFF), `desc` (a string), `data_structure`
  with `in` and `out`. Event keys: `id` (0x8000 to 0xFFFE), `desc` (a string), `data_structure` with
  `out`. A missing
  direction is `void`.
- Types: `void`, `bool`, `uint8/16/32/64`, `int8/16/32/64`, `float32/64`, or a struct name.
  A dotted type name resolves to its last part (`srp.apps.X`, `srp.env.X` and
  `srp.platform.sm.X` all mean `X`). Structs are non-empty, flat, ordered maps of `field: primitive`
  or `field: [primitive, N]`, a fixed-length array of N elements (1 ≤ N ≤ 65535, an integer, not a
  bool). The element type resolves like any type name; the array form must have exactly two items.
  The manifest spells an array field's type `"<primitive>[N]"`, e.g. `"uint8[768]"`.
  A struct name is not a primitive or `void`. The same struct defined identically twice is fine;
  differently is an error. Strings, enums, dynamic-length arrays, nested structs and arrays of
  structs or arrays are rejected (no definition uses them). An array may only be a struct field,
  not a method or event type of its own.
- Events: any non-void type. Methods: `in` and `out` are any type.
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
| method `control` | `send` (void input only), `buttons` (one per option), `text` (input box; primitive input only), `form` (one input per struct member; struct input only) | `send` for void input, `text` for a primitive, `form` for a struct |
| method `options` | `label`, `value`, `confirm`; see below | required for `buttons`, forbidden otherwise |
| method `confirm` | ask before sending; for `send`, `text` and `form` | false |
| event `divisor` | value = raw / divisor; integer events only (a float from the ECU is already in engineering units) | none |
| event `unit` | shown after the value; numeric events only | none |
| event `smoothing` | UI moving-average window in UI polls, one every 100 ms, so 40 is about 4 s (2 to 10000); numeric events only | none |
| event `max_age_ms` | the backend clears a value not refreshed for this long, so the UI shows `-` and the CSV an empty cell (1 to 3600000); for events the ECU sends cyclically, set well above the cycle | none (the value is kept until the ECU stops offering) |

Option rules: a `value` must fit the input type, through the same `check_value` the backend uses.
`bool` takes `true`, `false`, `0` or `1`; integer types take integers in range; `float32`/`float64`
take a finite number that fits the type. Any integer written as an option value, whatever the input
type, is within ±(2^53 − 1), the largest integer the web UI holds exactly. Values are unique within a method. Labels are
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
                "divisor": null, "unit": null, "smoothing": null, "max_age_ms": null}]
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
A struct input is a JSON object with exactly the struct's members, e.g.
`{"startrefueling": {"tank_id": 1, "target_value": 500}}`; each member takes what its type takes
below, and an array member takes a JSON list of exactly N such values.

Input is validated before the ECU is looked up. Anything else is 422 `{"error": "<what is wrong>"}`:

| Input type | Accepted |
| --- | --- |
| integer types | a JSON integer, or a string matching `-?[0-9]+`, within the type's range; never a bool or a float |
| `bool` | JSON `true`/`false`, the integers 0/1, or the strings `"true"`, `"false"`, `"0"`, `"1"` |
| `float32/64` | a JSON number, or a decimal string matching `-?([0-9]+(\.[0-9]*)?\|\.[0-9]+)([eE][-+]?[0-9]+)?` (no `+`, spaces, `_`, `nan` or `inf`), finite and within the type's range; never a bool |
| `void` | an empty body `{}`; any key is an error |
| struct | a JSON object with every member and no other key; each member as its type above, an array member as a list of exactly N values; an error names the member, e.g. `setconfig.value[5]: 256 is not a uint8 (0 to 255)` |
| `control: buttons` | additionally, the value must equal one of the option values |

The body must be an object with exactly the one key. A body that is not JSON, has a key twice,
contains `NaN`/`Infinity`, holds a number too large to convert, or is nested too deeply is invalid
input too (422), never a 500.

Commands sent while an ECU is offline wait up to 2.5 s for it, and reach it in the order they were
sent. An ECU that sends a stop offer is offline from then on, until it offers the service again, from
the same endpoint or a new one. A stop offer from another instance or version of the service does not stop commands.

Responses:

| Status | Body | When |
| --- | --- | --- |
| 200 | `{"result": value}` | ECU replied RESPONSE with E_OK; value decoded with `out_type` (`null` for void, a list of field values for structs, an array member as a nested list) |
| 400 | `{"error": "Error in method call", "code": "<ReturnCode name>"}` | ECU replied RESPONSE with another return code |
| 403 | `{"error": "requests from <origin> are not allowed"}` | the request has an `Origin` header that is neither in `CORS_ALLOWED_ORIGINS` nor the same IP address (or `localhost`) and port as its `Host`; nothing is sent. The same check guards `/save/start`, `/save/stop` and `/save/reset`. A request without `Origin` (curl, the native app) is not checked. A host name never counts as same-origin, because under DNS rebinding the attacker's page has the backend's address under the attacker's name, in both `Origin` and `Host` |
| 415 | `{"error": "the body must be sent as application/json"}` | the request's `Content-Type` is not `application/json`; nothing is sent. A browser sends a text/plain or form POST to another origin without a CORS preflight, so without this any web page could send commands |
| 422 | `{"error": "..."}` | invalid input, as above |
| 500 | `{"error": "..."}` | anything unexpected, including a message type other than RESPONSE or ERROR |
| 502 | `{"error": "ECU answered with an error message", "return_code": "<ReturnCode name>"}` | ECU replied with message type ERROR: an upstream failure, not a client error |
| 502 | `{"error": "ECU confirmed, but its reply does not match <out_type>", "sent": true, "payload": "<hex>"}` | ECU replied E_OK but the payload does not decode as `out_type` (wrong length, a bool byte other than 0/1); the command did run |
| 503 | `{"error": "<Service> (0x<service id, 4 hex digits>): ECU not found within 2.5s, command not sent", "sent": false}` | service not offered within 2.5 s |
| 503 | `{"error": "<Service> (0x<service id, 4 hex digits>): ECU went offline, command not sent", "sent": false}` | the ECU stopped offering the service between the lookup and the send; nothing was sent |
| 503 | `{"error": "<Service>: SOME/IP client did not start on <ip>:<port>: <error>", "sent": false, "reason": "client_not_started"}` | the backend's own SOME/IP client for this service failed to start; the ECU may be fine |
| 504 | `{"error": "Command sent, but the ECU did not confirm it", "sent": true}` | no reply within 10 s (someipy's reply timeout) |

A return code that is not one of the generic SOME/IP codes 0x00-0x0A, such as an ECU's own 0x20-0x5E, is named by its hex value (`"0x20"`) in `code` and `return_code`.

`/save/*` keeps its routes and response bodies; what changed is how the CSV file is written (see CSV).

## Socket.IO

Namespace `/<service slug>`. On connect the server emits `connected`
`{"message": "Connected to <slug> namespace"}` to the client. When the client emits
`<event slug>`, the server emits `<event slug>` `{"event_name": "<event slug>", "response": value}`
back to that client only. Value: `null` before the first event, the scaled number for scalars, a list
of field values in definition order for structs (an array member is a nested list). The value becomes `null` again when an event
payload does not decode (see Wire below), and a float the ECU sends as NaN or infinity is `null`
too. On an exception it emits `event_error` `{"error": "..."}`. Unknown event names get no reply.

## Wire

Little-endian, struct fields packed in definition order with no padding. A fixed-length array is its
N elements back to back, each as its primitive, with no length field: `uint8[768]` is 768 bytes. A
payload must have exactly the length of its type, and a `bool` byte must be 0 or 1; anything else
is a decode error (an event value becomes `null`, a method reply gives the 502 above).

Where these rules come from:

- The ECU's SOME/IP payloads are written by code that srp_platform's model generator emits (srp
  links `@srp_platform//...` and `//deployment/apps/<app>:someip_lib`). In srp_platform 0.0.10
  (`release-2503_someip_fi`, 1539d96), `tools/model_generator/ara/common/data_structure_parser.py`
  defaults a struct to `endian = "little"`, `data_structure_extractor.py` appends each member with
  `out.insert(out.end(), ...)` and reads it at the running sum of the earlier members' sizes, so
  there is no padding, and `someip/lib/someip_extractor.py` hands the whole payload to that
  converter. Compiled, it turns `RefuelRequestType {tank_id: 1, target_value: 500}` into `01f401`,
  the same bytes this codec writes.
- srp also has a big-endian serializer, `communication-core/network-data/network_data_type.h` with
  `core/common/endianess_converter.h` (it reverses the bytes). It is used for I2C and GPIO frame
  headers (`mw/i2c_service/data/header.h`, `mw/gpio_server/data`), not for SOME/IP payloads, so it
  does not apply here.
- Arrays: srp_platform up to 0.0.10 cannot load a `[type, N]` field at all (`CreateVariable` fails
  on the list), and the pinned srp `WORKSPACE` uses `release-2503`. A definition with arrays needs a
  newer platform (srp master uses `20261116-212020`), which was not available to check. The array
  rule follows the someipy fork the backend runs: `someipy/serialization.py` writes a
  `SomeIpFixedSizeArray` as its elements only, and only `SomeIpDynamicSizeArray` has a length
  field, which is also the SOME/IP rule for fixed-length arrays. Bench-test the first array
  service against a real ECU.

## CSV

Columns: `timestamp`, then `<service slug>_<event slug>` for every event, services by id, events by
id. A cell is empty for `null`, else `str(value)` (a struct is a Python list repr, with an array member
as a nested list, so the cell is quoted and stays one cell; scaled values are the scaled number). A recording appends to `data.csv` and writes the header only to a new or empty
file. If the existing file's header differs from the current columns (the system changed), that
file is rotated aside and a new `data.csv` is started, so one file never mixes two layouts.

## Desktop

The UI shows every service from `serviceDefinitions`, in id order. Controls come from the model:

- `send`: one SEND button. `text`: an input box (hint = input type) and SEND. `buttons`: one button
  per option, visible text `"<LABEL> (<value>)"`. `form`: one labelled input per struct member
  (helper text = member type) and SEND. An array member takes comma-separated values; a `uint8`
  array is a byte buffer and also takes `0x` hex (`0xdeadbeef`), needs 1 to N values, and values
  left out at its end are sent as `0` (so a 3-byte value in a 768-byte field is typed as 3 bytes; a
  blank one is an error, so SEND on an empty form cannot write N zeros). Other arrays need exactly
  N values. Every member is checked against its type before anything is sent; an error shows under
  its member and nothing is sent.
- Requests send the value as a string (`"1"`), as today; a form sends an object of strings, with an
  array member as a list of strings.
- Confirm: a dialog names the service, method and value (`Send an empty value to …` for an empty
  text box); cancel sends nothing. A tap outside the dialog does nothing, so the second tap of a quick
  double tap cannot cancel the command unseen; only CANCEL, SEND or Escape close it. CANCEL and SEND stay
  disabled for a double tap's time (`kDoubleTapTimeout`, 300 ms) after the dialog opens, so that second tap
  cannot land on SEND and confirm a parachute or primer command the operator never read.
- A second tap that would send the same value within a double tap's time (Flutter's `kDoubleTapTimeout`,
  300 ms) is ignored: the flight software answers a mode it is already in with `false`, so the result would
  read `Rejected (false)` although the first command worked. Another option (ABORT right after another
  mode), or the same one tapped again later (a retry), is sent at once.
- Results: the decoded value, or `Done` for a method whose reply type is `void`; a struct result shows as `name: value` pairs, an array member as its
  first 8 values and its length (`value: [0, 1, 2, 3, 4, 5, 6, 7, … (768 values)]`), with an ALL
  button that opens a dialog with every value as selectable text; `false` shows as `Rejected (false)` in red; a 502 with `"sent": true`
  shows `Sent, reply unreadable`; 503 shows `Not sent (ECU offline)`; 504 shows `Sent, not confirmed`;
  other failures show `Error`.
- Read-only (spectator) mode hides every method control.
- Events show the last value divided by nothing (the backend scales), then `unit` if set, with a
  `smoothing`-sample moving average if set. Scalars are rounded to two decimals; struct fields are shown as
  received, unrounded (a GPS coordinate rounded to two decimals is off by about a kilometre), an array
  member shortened as for results.
- The backend forgets every event value of an ECU that stops offering its service (a StopOffer, or no offer
  within the SD TTL), so the UI shows `-` and the CSV an empty cell instead of the last value as if live.
  A StopOffer clears the values at once, even if a new offer follows directly. An ECU that goes away without one
  keeps its values until the TTL in its offers runs out (5 s in the simulators, with an offer every 1 s).
  The real ECUs' offer TTL and cyclic offer delay are not known here: the
  flight software source has no SOME/IP-SD configuration. An ECU that offers with TTL 0xFFFFFF ("until reboot")
  is never timed out, so a pulled cable or a dead ECU would keep its last values, except those of events with a
  `max_age_ms` (next point). After an outage the client subscribes again; the simulators (someipy servers) do
  not resend current values on a new subscription, so an event they send only on change shows `-` until it
  next changes. That is deliberate: a change made during the outage was never received, so the old value may
  be wrong. On the rocket the gap is short for the engine state: the flight
  software's EngineService republishes `currentmode` every second, not only on change
  (`apps/ec/engine_service/engine_app.cpp`, `EngineApp::Run`).
- An ECU can keep offering while an event goes silent: the flight software's EnvApp sends each tank and
  chamber pressure every 50 ms, but when a sensor read fails it only logs `Don't receive new` and sends
  nothing (`apps/ec/env_service/env_service.cpp`, `GenericPressureLoop`; SecEnvApp's in `apps/sec_ec` is the
  same). So `srp_app.json` gives the six EnvApp and SecEnvApp pressures `max_age_ms` 2000: 40 missed cycles,
  and above the 1.25 s replay period of the test scenarios, so they never blank them. The backend clears a
  value older than that, so the UI shows `-` and the CSV an empty cell. Events without `max_age_ms`
  (temperatures, valve states, modes, which the flight software sends on change or with no fixed cycle)
  keep their last value while the ECU offers.
- Stable identifiers (tests depend on them): keys `service-card-<Service>`,
  `method-<Service>-<Method>`, `btn-<Service>-<Method>-<suffix>` where suffix is `send` or the
  option label lowercased with spaces as `-`, `input-…` (a form member: `input-<Service>-<Method>-<member>`), `result-…` (for a shortened
  struct result also `result-all-…`, the dialog `result-dialog-…`, its text `result-full-…` and
  `result-close-…`), `event-<Service>-<Event>`,
  `event-value-…`, `event-offline-…`; semantics `Service <Service>`,
  `<Service> <Method> <LABEL>`, `<Service> <Method> <member> input`, `<Service> <Method> result: <r>`, `<Service> <Event>: <v>`.

## nginx

A GET or HEAD gets a static file of the web build, or else `index.html`, so a reload or a typed link
on any app path (`/admin`, `/admin/`, a typo) gets the app. Every other method goes to the backend,
since every generated route is a POST, and so does `/save/`, the recorder's fixed routes, which
include GETs. FastAPI's `/docs` and `/openapi.json` are therefore not served on the UI port. Requests to the backend carry the `Host` the browser sent, port included (`$http_host`), so the backend
sees the UI's own `Origin` (`http://<host IP>:<DESKTOP_PORT>`) as same-origin; CI checks that the port is forwarded.
The reserved slugs above stop a service from being shadowed.
Nothing about nginx is generated.

## CI

- The jobs that need the definition (`python-unit`, the SOME/IP integration job and the web E2E
  job) check out with `submodules: true`. `system_definition` and `srp-simulations` are public,
  so no secret is needed and fork PRs run every job.
  `lint`, the Flutter job and `nginx-validate` do not need it, except as below.
- `ci.yml` is also a reusable workflow (`workflow_call`) with the inputs `definition_sha` and
  `srp_app_ref`. system_definition's `verify-srp-app.yaml` calls it on every PR and master push
  that changes `someip/`, with `github.sha`: for a PR that is the merge result (the PR merged into
  system_definition's master), for a push the pushed commit. So every definition change gets
  srp-app's whole CI as a check before it merges, with no credential. Called from another repository,
  `actions/checkout` defaults to the caller's repository, so every srp-app checkout names
  `Simba-Avionic/srp-app` and `srp_app_ref` when `definition_sha` is set, and
  `github.repository` with the run's own ref otherwise, which keeps runs here (and in forks)
  unchanged. Each job that uses the definition or the generated files (`python-unit`, the
  integration job, the Flutter job, `docker-build` and the web E2E job) then runs the local action
  `.github/actions/use-definition`: it moves the submodule to that commit and runs
  `make generate`, and a generation error fails the job with the codegen message in its log.
  Without `definition_sha` the action does nothing. In a called run `make generate-check` only
  confirms the regeneration, since the files were just generated. `lint` and `nginx-validate` do
  not read the definition or the generated files.
  - What is tested: srp-app's `feat/generate-from-system-definition` branch (PR 18) until it
    merges, then `master`. `verify-srp-app.yaml` names that branch twice (`@...` and
    `srp_app_ref`); after PR 18 merges, switch `@` to `master` and drop `srp_app_ref`.
  - Exactly one job, `python-unit`, passes `report: 'true'` to the action. It writes the run
    summary before generating, so even a red run names the srp-app commit and the
    system_definition commit it tested (an srp-app change can turn a definition PR red too), plus
    the manual way to bring the change into srp-app. After a successful generation it uploads
    `generated/` and `desktop/lib/generated/` as the artifact `srp-app-generated-<short sha>`.
  - The check is inactive until a system_definition maintainer merges `verify-srp-app.yaml` into
    its master. Before that, only a PR that adds the workflow runs it, since `pull_request` runs
    the workflow files of the PR's merge result.
  - Without a credential, committing the regenerated app into srp-app and opening the srp-app PR
    stay manual: run `regenerate.yml` here with `definition_ref` set to the tested
    system_definition commit (Actions → Regenerate from system_definition → Run workflow, using
    the workflow from the tested srp-app branch), which pushes the branch and gives a compare
    link, or follow the `git` and `make generate` commands in the run summary.
  - `definition_sha` is optional, because `release-docker.yml` calls this workflow with no inputs
    to test a release tag. Called from another repository without it, every checkout would take the
    caller's code, so `python-unit` fails right after its checkout when `codegen/__main__.py` is
    missing, with an error naming the repository it checked out. Forks have the file, so their runs
    are unaffected.
- `make generate-check` and the unit tests run in `python-unit`.
- The integration and web E2E suites call every method in the manifest: each option, SEND, `1`
  in a text box, and `1` in every member of a form (a `uint8` array typed as `1`, so zero-filled),
  and expect the simulator's reply (`true` for bool, zeros for a struct result). A definition with
  an array field runs on the built-in simulator, because `srp-simulations` cannot load one yet.
- `ruff` and `mypy` are pinned in `requirements-dev.txt`.
- `regenerate.yml` generates the app so that a definition change arrives as an srp-app PR that CI
  verifies and a person merges, with only the built-in `GITHUB_TOKEN`. (An srp-app PR opened
  automatically for each system_definition PR needs a credential; see the optional delivery
  below.)
  - On a PR from a branch of this repository that changes `system_definition` (a submodule bump)
    or `srp_app.json`, it runs `make generate` and, if anything changed, commits the output to
    the PR branch as `github-actions[bot]`. It never force-pushes: if the branch moved during the
    run, the push fails and the run for the new commit takes over. PRs from forks are skipped,
    because their token cannot push; `make generate-check` in CI tells the author to regenerate.
  - Run by hand (`workflow_dispatch`), it branches from the default branch, moves the submodule to
    `definition_ref` (default `master`; any ref of system_definition, such as a branch or
    `pull/<n>/head`, so a definition PR can be tried before it is merged there), regenerates and
    pushes `bot/system-definition-<short sha>`. It does not open the PR: the run summary has the
    link to open it. For a `pull/...` ref the summary also warns not to merge until the
    system_definition PR is merged, and to run it again with `master` then. If that branch already
    exists, the run fails before generating; merge or delete it first. If nothing changed, it
    pushes nothing.

  It uses only the built-in `GITHUB_TOKEN`. After pushing it starts CI on the branch with
  `gh workflow run ci.yml`, so CI runs without anyone's approval and its checks show on the
  branch's head commit. A PR may also list "workflows awaiting approval" for the bot's push; they
  can be approved or ignored. The dispatched CI tests the branch tip, not the result of merging it into
  the default branch, and nothing enforces a green run before merging (there are no required
  checks), so check the result before you merge. For a dispatched branch, opening the PR runs CI
  again through `pull_request`, this time on the merge result; that second run is deliberate. If a
  person changes `system_definition` or `srp_app.json` without running `make generate`, the first
  CI run on their commit fails (`make generate-check` finds the generated files stale); the bot's
  commit supersedes it. When generation fails, the run fails with the error in its log and
  pushes nothing. Review the diff of `generated/system.json`, which is the interface change.
- Optional delivery: system_definition's `deliver-srp-app.yaml` opens an srp-app PR for every
  system_definition PR that changes `someip/`, once the secret `SRP_APP_TOKEN` exists there.
  Without the secret it ends green with one notice saying how to turn it on. With it:
  - On every push to the definition PR it checks out srp-app's `srp_app_ref` branch with the
    token, moves the submodule to the PR's head commit, runs `make generate` and pushes
    `bot/system-definition-pr-<number>` with `--force-with-lease` (one branch per definition PR,
    rebuilt each time as one commit on top of `srp_app_ref`, so a rewritten `srp_app_ref` is
    picked up too). It refuses to overwrite the branch when its tip is not the workflow's own
    commit (committer `github-actions[bot]` and the subject
    `chore: regenerate from system_definition PR #<number>`), so a commit or amend someone pushed
    there is kept. The commits are authored and committed as `github-actions[bot]`; the token's
    account shows only as the pusher and as the author of the srp-app PR. It opens the srp-app PR
    (against `srp_app_ref`) the first time and edits it afterwards; the PR links the definition
    PR, and one comment on the definition PR links back and is updated in place. When the branch
    is already up to date it still checks the PR and the comment, so re-running a run whose PR
    step failed opens the PR; a run that would change nothing changes nothing.
  - When the definition PR is merged, it rebuilds the branch from the merge commit on
    system_definition's master and leaves the srp-app PR open for a person to merge. When the
    definition PR is closed unmerged, it closes the srp-app PR and deletes the branch.
  - It never merges anything, runs one at a time per definition PR (never cancelled), and does
    nothing for PRs from forks, which get no secrets; it says so in a notice.

  Security: anyone who can push a branch to system_definition can read the secret through a workflow
  on that branch (on any pushed branch, not only in a PR), so the token gives them what its account
  can do in srp-app. Keep that small: create the token on a machine account (a GitHub user kept for
  automation, and a member of Simba-Avionic, which a fine-grained token for the organization needs)
  that has the Write role on srp-app, not Maintain or Admin, and is on no ruleset or
  branch-protection bypass list, so it cannot push to protected branches or merge without a review.
  A GitHub App installed only on srp-app with the two permissions below, and not on a bypass list,
  does the same without an account.

  To turn it on with a fine-grained personal access token:
  1. Signed in as the machine account, open GitHub → Settings → Developer settings → Personal
     access tokens → Fine-grained tokens → Generate new token.
  2. Resource owner: `Simba-Avionic`. Expiration: pick a date and note it (the organization may cap
     how long fine-grained tokens can last). Repository access: Only select
     repositories → `srp-app`.
  3. Repository permissions: Contents → Read and write, Pull requests → Read and write. Metadata
     → Read-only is added automatically. Nothing else. Workflows is not needed while
     `srp_app_ref` does not change `.github/workflows/`. Each rebuild puts the bot branch on the
     current `srp_app_ref`, so after a workflow change there GitHub may refuse the push ('without
     `workflows` permission'); then add Workflows → Read and write to the token (or the App) and
     re-run.
  4. Generate the token and copy it. If the organization requires approval for fine-grained
     tokens, an organization owner approves it under the organization's Settings → Personal
     access tokens → Pending requests; until then it cannot access srp-app.
  5. In system_definition: Settings → Secrets and variables → Actions → New repository secret,
     name `SRP_APP_TOKEN`, value the token.
  6. Push to an open definition PR (or open one): the run's first step says whether delivery is on.

  The srp-app PRs are opened by the machine account, so a code owner
  (`@Simba-Avionic/avionic-admin` or `@KrzysKond`) other than that account approves them. Expiry:
  GitHub emails the machine account's address about a week before the token expires, so send
  that mail to someone who reads it. After that, delivery runs fail at their first access to
  srp-app ("Checkout srp-app", or the close step) with an authentication error, and the "Deliver
  to srp-app" check stays red until the secret is renewed: regenerate the token on the same page
  (or create a new one as above) and update the secret's value under Settings → Secrets and variables → Actions → `SRP_APP_TOKEN`. Deleting the
  secret turns delivery off again.

  Alternative, a GitHub App (no owner account, no expiry to renew): create an app owned by
  Simba-Avionic with repository permissions Contents and Pull requests read and write, install it
  on srp-app only, store its App ID and private key in system_definition as secrets, and add a
  first step `actions/create-github-app-token@v1` (with `owner: Simba-Avionic` and
  `repositories: srp-app`) whose `token` output replaces `secrets.SRP_APP_TOKEN` in the workflow.
  An app token lasts an hour, so it is minted per run and is not stored as `SRP_APP_TOKEN`.
