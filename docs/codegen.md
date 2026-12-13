# Generated from the system definition

srp-app has no per-service code. `system_definition/` (the SOME/IP contract) plus `srp_app.json`
(what the contract cannot say) are the only inputs. `make generate` turns them into
`generated/system.json`, `desktop/lib/generated/system.g.dart` and the nginx route list. Generic
backend and UI code reads those files. CI fails when the committed output is stale.

```
system_definition/someip/**.json ─┐
                                   ├─ codegen.definitions ─ codegen.overlay ─ codegen.manifest ─┬─ generated/system.json ─────── proxy + api (runtime)
srp_app.json ──────────────────────┘                                                            ├─ desktop/lib/generated/system.g.dart ─ desktop
                                                                                                 └─ desktop/nginx/nginx.conf.template (route regex)
```

## Modules

| Module | Owns |
| --- | --- |
| `codegen/definitions.py` | Reads `someip/**/*.json` into frozen dataclasses. Strict: unknown keys, duplicate services or ids, unresolved types, struct conflicts are `DefinitionError` naming the file and dotted path. |
| `codegen/overlay.py` | Reads `srp_app.json`. Every key must point at something in the definition. `OverlayError` with dotted path. |
| `codegen/model.py` | The manifest dataclasses, `build_manifest(definitions, overlay, commit)`, `load_manifest(path)`, `dump_manifest(manifest)`. Shared by the generator and the backend. |
| `codegen/emit.py` | Renders the Dart model and the nginx regex from a `Manifest`. |
| `codegen/__main__.py` | `python -m codegen [--check]`. Writes the three outputs, or with `--check` exits 1 and prints a diff if any differ. |
| `proxy/app/codec.py` | Generic little-endian codec for primitives and flat structs, plus `parse_argument(type, raw)` for REST input. |
| `proxy/app/service_client.py` | One `ServiceClient` per manifest service: someipy client, event cache, `call(method, value)`, offline check. |
| `api/app.py` | Builds every route, Socket.IO handler, client task and CSV column from the manifest in loops. |

`api/<service>/`, `proxy/app/services/`, `proxy/app/dataclasses/`, `proxy/parsers/`,
`proxy/app/pressure.py`, `proxy/app/temperature.py`, `desktop/lib/generate/` and
`desktop/lib/data/services_config.dart` are deleted.

## Definition rules

- Files: every `*.json` under `someip/`. Keys allowed at the top: `include`, `package`, `someip`,
  `data_structure`, `endian`. `include` is ignored: types resolve globally.
- Service keys: `service_id`, `major_version` (default 1), `minor_version` (default 0), `methods`,
  `events`. Method keys: `id`, `desc`, `data_structure` (`in`, `out`, each `{"type": ...}`, missing
  means `void`). Event keys: `id`, `desc`, `data_structure` (`out`).
- Types: `void`, `bool`, `uint8/16/32/64`, `int8/16/32/64`, `float32/64`, or a struct name. A
  qualified name `srp.apps.X` resolves to `X`. Structs are flat, ordered `field: primitive` maps.
  Two identical definitions of one struct are allowed; different ones are an error.
- Unique: service names, `service_id`, method ids and event ids within a service, and the lowercase
  slug of every service, method and event (it is the URL and event name).
- A key the rules do not list is an error, unless `srp_app.json` lists it under
  `known_definition_defects`. A listed defect that no longer exists is also an error, so the list
  empties itself when upstream is fixed.

## Overlay: `srp_app.json`

Only these keys exist. Everything is optional.

```json
{
  "network": {"sd_multicast_ip": "224.224.224.245", "sd_port": 30490, "client_port_base": 10319},
  "known_definition_defects": ["someip.MainService.NewHBStatus"],
  "services": {
    "EngineService": {
      "methods": {
        "SetMode": {
          "control": "buttons",
          "options": [
            {"label": "DISARM", "value": 1},
            {"label": "ARM", "value": 2, "confirm": true},
            {"label": "LAUNCH", "value": 3, "confirm": true},
            {"label": "ABORT", "value": 64}
          ]
        }
      }
    },
    "EnvApp": {"events": {"newOxidizerPressEvent": {"divisor": 100, "unit": "bar", "smoothing": 40}}}
  }
}
```

The overlay is JSON, like the definition, so it needs no extra dependency and could move into
`system_definition` unchanged. `network` defaults are the values shown. Services get
`client_port_base + index`, ordered by `service_id`. `known_definition_defects` lists dotted paths
of keys the loader would otherwise reject.

| Key | Meaning | Default |
| --- | --- | --- |
| method `control` | `send` (one button, void input), `buttons` (one per option), `text` (input box) | `send` if input is void, else `text` |
| method `options` | `label`, `value` (must fit the input type), `confirm` | required for `buttons`, forbidden otherwise |
| method `confirm` | ask before sending (for `send` and `text`) | false |
| event `divisor` | value sent = raw / divisor (scalar numeric events only) | none |
| event `unit` | shown after the value | none |
| event `smoothing` | UI moving-average window, in samples | none |

## Manifest: `generated/system.json`

```json
{
  "system_definition_commit": "89bd9a3…",
  "network": {"sd_multicast_ip": "224.224.224.245", "sd_port": 30490},
  "structs": {"BME280DataStructure": [["temperature", "float32"], ["humidity", "float32"], ["altitude", "float32"]]},
  "services": [
    {
      "name": "EngineService", "slug": "engineservice", "id": 518, "major_version": 1,
      "instance_id": 1, "client_port": 10322, "eventgroup_id": 32769,
      "methods": [{"name": "SetMode", "slug": "setmode", "id": 2, "in_type": "uint8", "out_type": "bool",
                   "control": "buttons", "confirm": false,
                   "options": [{"label": "DISARM", "value": 1, "confirm": false}]}],
      "events": [{"name": "CurrentMode", "slug": "currentmode", "id": 32769, "type": "uint8",
                  "divisor": null, "unit": null, "smoothing": null}]
    }
  ]
}
```

Services are ordered by `service_id`, methods and events by `id`. `eventgroup_id` is the lowest
event id; a service without events has none. JSON is written with sorted keys, two-space indent
and a trailing newline, so it diffs cleanly.

## Wire contract (unchanged unless listed below)

- `POST /<service slug>/<method slug>` with body `{"<method slug>": value}` (`{}` for void).
  200 `{"result": value}`; 400 `{"error": "Error in method call", "code": name}`; 500
  `{"error": ...}`; 503 `{"error": ..., "sent": false}` when the ECU is not found within 2.5 s;
  504 `{"error": "Command sent, but the ECU did not confirm it", "sent": true}`.
- Socket.IO namespace `/<service slug>`. On connect: `connected`
  `{"message": "Connected to <slug> namespace"}`. Emitting `<event slug>` returns
  `{"event_name": "<event slug>", "response": value}` where value is the last value, `null`
  before any, a list of field values in order for structs. Unknown events get no reply.
- CSV: `timestamp` plus `<service slug>_<event slug>` per event, services by id, events by id.
- `tests/contract/golden/*.json` holds the full recorded contract.

## Deliberate contract changes

| Change | Why |
| --- | --- |
| ServoService events `newpressurefeedmainvalveevent`, `newpressurefeedventvalveevent` | names come from the definition |
| SysStatService decodes `SysStatType` as 3 × float32 | definition says float32; today it returns garbage `[0, 0, 192]` |
| FcRadioService gains `setgseoxidizerfillvalve`, `setgsepfsfillvalve` and 3 GSE events | in the definition, missing from the app |
| EnvAppFc board temperatures divided by 10 | same sensors as EnvApp; the test suite marks the raw value a bug |
| CSV has a column for every event of every service, ordered by id | built from the definition, not a hand list |
| Malformed or out-of-range input gives 422 `{"error": ...}` instead of 500 with Python text | validated against the input type before sending |
| The UI shows all services, and asks before ARM, LAUNCH, primer and parachute commands | definition-driven; safety |
