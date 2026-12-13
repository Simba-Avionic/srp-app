# SRP-App Testing Playbook

Ground-station verification guide for **SimLE Orzeł 7 (`srp-app`)** — covering the Python SOME/IP proxy, FastAPI REST & Socket.IO server, CSV flight-data logger, Flutter Desktop/Web UI, and Nginx/Docker deployment.

---

## 1. Testing Pyramid

```
                         /\
                        /  \
                       /    \      Layer 5: Nginx & Docker Validation
                      / Nginx\     desktop/docker-entrypoint.sh, config.json escaping,
                     /--------\    nginx -t inside nginx:1.27-alpine, reverse-proxy routes
                    /          \
                   /  Playwright\  Layer 4: Full-Stack Web E2E (tests/e2e_web)
                  /  Chromium E2E\ Flutter Web + FastAPI/Socket.IO + real srp-simulations
                 /----------------\
                /   Flutter Unit & \ Layer 3: Frontend Verification (desktop/test)
               /    Widget Tests    \ flutter analyze, widget rendering, formatting, auth
              /----------------------\
             / 17-Service SOME/IP     \ Layer 2: Backend Integration & Safety (tests/integration)
            /  Integration, CSV &      \ Real UDP multicast SD + srp-simulations, all 17 services,
           /   Failure-Mode Suite       \ REST RPC, Socket.IO, CSV durability, safety & interlocks
          /------------------------------\
         /   Python Unit & Wire-Contract  \ Layer 1: Fast Isolated Unit Tests (tests/unit)
        /    Serialization / Schema Drift  \ SOME/IP structs, sensor scaling, api/common,
       /____________________________________\ system_definition JSON contract checks
```

### Pytest Markers (`pyproject.toml`)

Run focused slices with `pytest -m <marker>` (or target directories directly such as `pytest tests/unit`, `pytest tests/integration`, `pytest tests/e2e_web`):

| Marker | Scope | Requires live UDP / simulator? |
|--------|-------|-------------------------------|
| `unit` | Isolated unit tests, wire serialization, scaling math, `system_definition` contract (`tests/unit`) | No |
| `integration` | Backend integration tests (`tests/integration`: live SOME/IP suites + Nginx/entrypoint checks) | Yes (except `nginx`) |
| `someip` | Live SOME/IP Service Discovery, event subscriptions, and RPC method calls | Yes |
| `safety` | Timeouts, auth, ECU disconnect, malformed inputs, failure modes (`tests/integration/test_safety_and_failure_modes.py`) | Yes |
| `csv` | `/save/*` lifecycle, column schema, crash durability, restart behavior (`tests/integration/test_csv_durability.py`) | Yes |
| `nginx` | Nginx route regex coverage, WebSocket headers, `docker-entrypoint.sh` (`tests/integration/test_nginx_and_docker_config.py`) | No (Docker optional) |
| `e2e_web` | Headless Chromium Playwright tests against built Flutter Web bundle (`tests/e2e_web`) | Yes |
| `slow` | Long-running reconnect, soak, or Chromium browser E2E scenarios | Yes |
| `contract` | Golden wire-contract recordings of REST, Socket.IO, CSV save and offline-ECU behaviour (`tests/contract`) | Yes |

---

## 2. Quick-Start Commands

### One-time host setup (Linux / Raspberry Pi)

1. Install Python 3.12+ development & test dependencies (`requirements.txt` and `requirements-dev.txt` both pin `someipy` to commit `095d168a0c3561da4648feffe5d3eecf8bcee581`, matching `srp-simulations`):

   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -r requirements-dev.txt
   .venv/bin/python -m playwright install --with-deps chromium
   ```

2. Fetch Flutter packages (also run automatically by `make test-flutter` if `desktop/.dart_tool/package_config.json` is missing):

   ```bash
   cd desktop && flutter pub get
   ```

3. Enable loopback multicast and the simulator loopback alias required by `someipy` and `srp-simulations`:

   ```bash
   sudo ip addr add 224.224.224.245 dev lo autojoin
   sudo ip addr add 127.0.0.2/8 dev lo
   ```

### Running the suites

`Makefile` automatically uses `.venv/bin/python` when `.venv` is present and falls back to `python3` (override anytime with `PYTHON=/path/to/python`).

```bash
# What CI's python-unit and lint jobs run: generated files up to date, ruff, mypy, unit tests
make check

# Layer 1: Fast Python unit & wire-contract tests (seconds, no sockets)
make test-unit

# Layer 3: Flutter static analysis + Dart unit/widget tests
# (automatically runs `flutter pub get` when desktop/.dart_tool/package_config.json is absent)
make test-flutter

# Layer 2: Live 17-service SOME/IP integration, API, Socket.IO, CSV, safety, nginx
make test-integration

# Build the release Flutter Web bundle for E2E (same flags as desktop/Dockerfile)
make build-web-e2e

# Layer 4: Full-stack Playwright Chromium E2E (uses --timeout=180; requires desktop/build/web)
make test-e2e-web

# Full sequential verification pipeline (unit -> flutter -> integration -> build-web-e2e -> e2e-web)
make test-all
```

### Wire contract suite (`tests/contract`)

The contract suite records what the running backend does on the wire (REST, Socket.IO, CSV save, offline ECU) against the simulator and compares it with the golden files in `tests/contract/golden/`. It needs the same loopback multicast setup as the integration tests.

```bash
# Compare against the goldens
pytest tests/contract -m contract

# Re-record the goldens after a deliberate contract change, then review and commit the diff
python -m tests.contract.record
```

> **Tip:** `make test-all` rebuilds the Flutter Web bundle (`build-web-e2e`) right before `test-e2e-web` so it works on clean checkouts and never tests a stale bundle, and `Makefile` sets `.NOTPARALLEL:` for test targets so even explicit `make -j test-integration test-e2e-web` runs strictly sequentially, preventing UDP port collisions on SOME/IP SD (`30490`) and service client ports (`10319-10335`).

---

## 3. Repository Discovery (`srp-simulations` & `system_definition`)

The integration, contract, and E2E suites use the real SimBa board simulator (`Simba-Avionic/srp-simulations`) and canonical service schemas (`Simba-Avionic/system_definition`).

### Standard sibling directory layout

Place all three repositories side-by-side in the same parent folder (this also matches `srp-simulations/app/settings.py`, which resolves `ROOT.parent / "system_definition/someip"`):

```text
<workspace-parent>/
├── srp-app/              # this repository
├── srp-simulations/      # https://github.com/Simba-Avionic/srp-simulations
└── system_definition/    # https://github.com/Simba-Avionic/system_definition
```

### Environment variable overrides

If your checkouts or runtime output paths live in custom locations, override them via environment variables:

| Environment Variable | Default Auto-Discovery | Purpose |
|----------------------|------------------------|---------|
| `SRP_SIMULATIONS_DIR` | `../srp-simulations` | Path to `srp-simulations` checkout launched by integration & E2E fixtures |
| `SYSTEM_DEFINITION_DIR` | `./system_definition` submodule if populated, else `../system_definition` | Path to `system_definition` containing `someip/**/service.json` schemas |
| `SRP_LOGS_DIR` | `<repo>/logs` | Directory where `api/app.py` writes rotating `app_{time}.log` files (override in tests to avoid polluting `<repo>/logs`) |
| `SRP_CSV_DATA_DIR` | `<repo>/desktop/data/csv` | Directory where `api/save_to_file/router.py` reads/writes `data.csv` |

In GitHub Actions (`.github/workflows/ci.yml`), srp-app is checked out with the `system_definition` submodule (`submodules: true`, token `secrets.SIMBA_REPO_TOKEN || github.token`), so tests use the pinned commit. The integration and E2E jobs check out `srp-simulations` next to `srp-app` and symlink `system_definition` beside it, because `srp-simulations` reads `../system_definition`. On `push`, `workflow_dispatch` and same-repo PRs the submodule is **required**. External fork PRs get no token: `python-unit` runs without the submodule and skips `make generate-check`, and the integration and E2E jobs are skipped.

---

## 4. Known Bugs & Rewrite Safety Checklist (`XFAIL` Tracker)

The test suite encodes known operational defects and safety gaps as strict **`@pytest.mark.xfail`** tests (`xfail_strict = true` in `pyproject.toml`) so they stay visible in every CI run and automatically fail with `XPASS` as soon as the underlying bug is fixed during the ground-station rewrite.

**Rule for the rewrite:** Do not delete an `xfail` test — fix the underlying bug and flip the test to a strict passing assertion.

### Tracked `@pytest.mark.xfail` Tests (124 collected strict `XFAIL` items across 27 test functions)

| # | Area | Severity | Defect / Safety Gap | Code Location | Exact Pytest Node ID(s) | Count | Required Fix for Launch Readiness |
|---|------|----------|---------------------|---------------|-------------------------|------:|-----------------------------------|
| 1 | SOME/IP RPC | — | **Fixed.** Offline-ECU RPCs now fail fast with HTTP 503 and `"sent": false`; the former xfail is the passing test `tests/integration/test_safety_and_failure_modes.py::TestOfflineEcuFaultInjection::test_offline_ecu_should_fail_fast_with_503_not_sent`. | `proxy/app/service_client.py` | — | 0 | — |
| 2 | Security / Auth & CORS | **Critical** | **No backend authentication, destructive unauthenticated `/save/reset`, plaintext `/config.json`, & wildcard+credentials CORS.** All actuation endpoints and `POST /save/reset` accept unauthenticated HTTP requests on port `5000`; `CORSMiddleware` pairs `allow_origins=['*']` with `allow_credentials=True` (reflecting arbitrary `Origin`s); `docker-entrypoint.sh` writes `ADMIN_PASSWORD` in plaintext to `/config.json`. | `api/app.py`, `api/*/router.py`, `api/save_to_file/router.py`, `desktop/docker-entrypoint.sh`, `desktop/lib/config/admin_config.dart` | `tests/integration/test_safety_and_failure_modes.py::TestSafetyUnderLoadAndValidation::test_actuation_endpoints_should_require_auth` (`[/engineservice/setmode-payload0]`, `[/primerservice/startprime-payload1]`, `[/recoveryservice/openreefedparachute-payload2]`, `[/recoveryservice/unreefeparachute-payload3]`, `[/servoservice/setoxidizermainvalve-payload4]`, `[/secservoservice/setetanolmainvalve-payload5]`, `[/mainservice/setmode-payload6]`)<br>`tests/integration/test_safety_and_failure_modes.py::TestSafetyUnderLoadAndValidation::test_unauthenticated_destructive_save_reset_should_require_auth`<br>`tests/integration/test_safety_and_failure_modes.py::TestSafetyUnderLoadAndValidation::test_cors_should_reject_evil_origin_for_cross_origin_actuation` | 9 | Enforce server-side RBAC/token authentication on all mutating routes, remove plaintext password delivery from `/config.json`, and restrict CORS to an explicit origin allowlist. |
| 3 | Pyrotechnic Safety | **Critical** | **Single unauthenticated void `{}` POST fires pyrotechnic recovery & primer circuits.** `RecoveryService` (`OpenReefedParachute`, `UnreefeParachute`) and `PrimerService` (`StartPrime`) transmit UDP packets on a bare `{}` request with no auth or two-step interlock. | `api/recoveryservice/router.py`, `api/primerservice/router.py` | `tests/integration/test_safety_and_failure_modes.py::TestSafetyUnderLoadAndValidation::test_pyrotechnic_endpoints_should_require_auth_or_interlock` (`[/recoveryservice/openreefedparachute-RecoveryService-OpenReefedParachute]`, `[/recoveryservice/unreefeparachute-RecoveryService-UnreefeParachute]`, `[/primerservice/startprime-PrimerService-StartPrime]`) | 3 | Require server-side authentication and explicit arming/confirmation interlocks before transmitting pyrotechnic SOME/IP commands. |
| 4 | Input Validation | **High** | **Malformed RPC payloads return HTTP 500 and domain-invalid integers (`99`/`2`), floats (`1.5`), & bools (`True`/`False`) are silently coerced and transmitted.** Routers accept untyped `dict = Body(...)`, coerce via `int()`, and catch serialization exceptions as HTTP 500 instead of HTTP 422. | `api/engineservice/router.py`, `api/servoservice/router.py`, `api/*/router.py` | `tests/integration/test_safety_and_failure_modes.py::TestSafetyUnderLoadAndValidation::test_bad_input_should_return_http_422` (`[/engineservice/setmode-payload0]`..`[payload5]`, `[/servoservice/setoxidizermainvalve-payload6]`)<br>`tests/integration/test_safety_and_failure_modes.py::TestSafetyUnderLoadAndValidation::test_domain_invalid_float_and_bool_inputs_should_return_422` (`[engine-domain-invalid-99]`, `[engine-float-1.5]`, `[engine-bool-True]`, `[engine-bool-False]`, `[valve-domain-invalid-2]`, `[valve-float-1.5]`, `[valve-bool-True]`, `[valve-bool-False]`) | 15 | Validate all RPC request bodies with strict Pydantic v2 models (`StrictInt`/`IntEnum`) before calling `find_service()` so invalid payloads return `422 Unprocessable Entity`. |
| 5 | Telemetry Freshness | **High** | **No backend stale-data or ECU-disconnect detection.** Service managers cache the last received value indefinitely (`self.<event>`) with no timestamp or SD TTL expiry, serving frozen sensor values after an ECU loses power or network link. | `proxy/app/services/*.py`, `api/*/socketio.py` | `tests/integration/test_safety_and_failure_modes.py::TestEcuDisconnectStaleTelemetry::test_disconnected_ecu_should_detect_stale_telemetry` | 1 | Track per-event receive timestamps and SD TTL liveness in managers, emitting explicit staleness/connection metadata (`stale`/`connected`/`age_ms`) or clearing expired telemetry. |
| 6 | Wire Serialization | **High** | **Unsafe `Bool` parsing, non-binary `Bool` wire bytes, unchecked struct payload lengths, and broken `.serialize()` on structs & void payloads.** `Bool.from_json()` uses `bool()` (so `"false"`/`"0"` serialize as `True`), `Bool.deserialize()` ignores `0x02..0xFF`, `structs.py` silently truncates oversized payloads, and all 9 struct wrappers + 7 void payloads crash on `.serialize()`. | `proxy/app/dataclasses/*.py`, `proxy/app/dataclasses/structs.py`, `proxy/parsers/json_to_dataclass.py` | `tests/unit/test_someip_serialization.py::test_bool_payload_from_json_falsy_strings_should_serialize_false` (54 items: `false`/`0` × 27 Bool classes)<br>`tests/unit/test_someip_serialization.py::test_bool_deserialize_rejects_non_binary_wire_bytes` (`[\x02]`, `[\xff]`)<br>`tests/unit/test_someip_serialization.py::test_struct_oversized_payload_must_raise_value_error` (all 8 structs)<br>`tests/unit/test_someip_serialization.py::test_struct_wrapper_serialize_should_match_wire_layout` (all 9 struct event `Out` wrappers)<br>`tests/unit/test_someip_serialization.py::test_void_payload_serialize_should_return_empty_bytes` (all 7 void `In` classes) | 80 | Implement strict `Bool` parsing and `0x00`/`0x01` validation, enforce exact byte lengths in `structs.py` `deserialize()`, and implement `.serialize()` / `__len__()` on all structs and void payloads. |
| 7 | Wire Contract Drift | **High** | **`SysStatType` drift from `system_definition`.** `SysStatType` in `structs.py` decodes 3× `Uint8` (3 bytes) while `system_definition/someip/sys_stat_service/sys_stat_data_type.json` and `srp-simulations` specify 3× `float32` (12 bytes). | `proxy/app/dataclasses/structs.py` | `tests/unit/test_system_definition_contract.py::test_structs_wire_types_and_order_match_system_definition[SysStatType]`<br>`tests/integration/test_socketio_events_someip.py::TestTelemetry17Services::test_sysstatservice_float32_contract_drift`<br>`tests/e2e_web/test_live_telemetry_e2e.py::test_sysstatservice_renders_exact_float32_telemetry_e2e` | 3 | Regenerate `SysStatType` directly from `system_definition` (3× `Float32`) and verify unit, Socket.IO, and Chromium E2E tests flip green. |
| 8 | Wire Contract Drift | **High** | **`FcRadioService` drift from `system_definition`.** `FcRadioService` (ID `545`) only subscribes to event `32769` and is missing both GSE fill-valve methods (`SetGSEOxidizerFillValve`, `SetGSEPFSFillValve`), 3 GSE pressure/mass events (`32770`–`32772`), its FastAPI router, and router registration in `api/app.py`. | `proxy/app/services/fcradioservice.py`, `proxy/app/dataclasses/fcradioservice_dataclass.py`, `api/fcradioservice/`, `api/app.py` | `tests/unit/test_system_definition_contract.py::test_service_methods_match_system_definition[FcRadioService]`<br>`tests/unit/test_system_definition_contract.py::test_service_event_ids_match_system_definition[FcRadioService]`<br>`tests/unit/test_system_definition_contract.py::test_service_dataclass_method_wire_types_match_system_definition[FcRadioService]`<br>`tests/unit/test_system_definition_contract.py::test_service_dataclass_event_wire_types_match_system_definition[FcRadioService]`<br>`tests/unit/test_system_definition_contract.py::test_api_router_matches_service_methods_and_deserialization_classes[FcRadioService]`<br>`tests/unit/test_system_definition_contract.py::test_api_app_ast_includes_routers_for_rpc_services[FcRadioService]` | 6 | Regenerate `FcRadioService` dataclasses, manager, FastAPI router, and `api/app.py` registration from `system_definition/someip/radio_service/service.json`. |
| 9 | Wire Contract Drift | **Medium** | **`ServoService` dropped `"Valve"` suffix on pressure-feed events.** Events `32772`/`32773` are named `newPressureFeedMainEvent` / `newPressureFeedVentEvent` instead of `newPressureFeedMainValveEvent` / `newPressureFeedVentValveEvent` from `system_definition`. | `proxy/app/services/servoservice.py`, `proxy/app/dataclasses/servoservice_dataclass.py`, `api/servoservice/socketio.py`, `desktop/lib/data/services_config.dart` | `tests/unit/test_system_definition_contract.py::test_service_dataclass_event_wire_types_match_system_definition[ServoService]`<br>`tests/unit/test_system_definition_contract.py::test_servoservice_pressure_feed_event_names_match_system_definition` | 2 | Reconcile event names across `system_definition`, generated Python modules, Socket.IO events, and Flutter UI config. |
| 10 | Telemetry Scaling | **High** | **`EnvAppFc` board temperatures are unscaled raw values.** `EnvAppFcManager` stores raw `newBoardTempEvent_1..3` int16 values directly instead of applying `temperature_from_raw(...)` (`raw / 10.0`) like `EnvApp` and `SecEnvApp`. | `proxy/app/services/envappfc.py` | `tests/integration/test_socketio_events_someip.py::TestTelemetry17Services::test_envappfc_board_temps_should_be_si_scaled` | 1 | Apply canonical FC board temperature conversion (verified against `system_definition` & FC firmware) via declarative calibration metadata. |
| 11 | Telemetry Recording | **High** | **4 of 17 services missing from CSV logger (including `ApogeeDetectService`).** `api/save_to_file/router.py` only registers 13 managers, omitting `ApogeeDetectServiceManager`, `FileLoggerAppManager`, `FcRadioServiceManager`, and `RadioServiceManager`. | `api/save_to_file/router.py` (`managers` list) | `tests/integration/test_csv_durability.py::TestCsvRecordingLifecycle::test_csv_includes_apogee_radio_fcradio_and_filelogger_columns` | 1 | Register all 17 service managers from a single shared service registry so flight-critical apogee & radio telemetry is never dropped from `data.csv`. |
| 12 | CSV Integrity | **Medium** | **Duplicate CSV header written on server restart.** `first_write = True` is an in-memory flag that never inspects whether `data.csv` already exists and is non-empty, appending a second header row mid-file after a proxy restart. | `api/save_to_file/router.py` (`first_write`, `write_row_to_csv`) | `tests/integration/test_csv_durability.py::test_server_restart_with_existing_csv_does_not_duplicate_header` | 1 | Check `not os.path.exists(csv_filename) or os.path.getsize(csv_filename) == 0` under `csv_lock` before writing the header (or rotate per-session timestamped CSV files). |
| 13 | Error Handling | **Medium** | **`api/common.py` returns implicit `None` on unexpected `MessageType`.** `process_method_result()` only handles `MessageType.RESPONSE` and `MessageType.ERROR`; any other message type falls through and returns `None`, causing FastAPI to respond `200 OK` with `null`. | `api/common.py` (`process_method_result`) | `tests/unit/test_scaling_and_parsers.py::test_process_method_result_unexpected_message_type_should_not_return_none` | 1 | Add an explicit `else:` branch returning `502 Bad Gateway` / `500 Internal Server Error` with diagnostic message type and payload details. |
| 14 | Configuration | **Medium** | **`proxy/app/settings.py` crashes on empty-string env vars.** `_get()` treats `SD_PORT=""` as a present value and fails with `ValueError` instead of falling back to the default. | `proxy/app/settings.py` (`_get`) | `tests/unit/test_scaling_and_parsers.py::test_settings_empty_env_vars_should_fallback_to_defaults` | 1 | Treat empty/whitespace-only environment variables as unset and fall back to defaults. |
| **Total** | | | | | **27 unique test functions** | **124** | |

### Additional Rewrite Safety Gaps (Architectural — Not Yet Covered by `@pytest.mark.xfail`)

These known launch-readiness defects are documented here for the ground-station rewrite and should gain dedicated automated tests as they are implemented:

| Area | Severity | Defect / Safety Gap | Code Location | Required Fix for Launch Readiness |
|------|----------|---------------------|---------------|-----------------------------------|
| Actuation Safety | **Critical** | **No UI confirmation dialogs, arming state machine, or ABORT-priority latch for engine/valve commands.** Clicking `EngineService.SetMode` (`ARM` / `LAUNCH`), `ServoService` / `SecServoService` valves, or `MainService` immediately fires UDP actuation packets on a single click without UI confirmation or backend state-machine arbitration (pyrotechnic `RecoveryService`/`PrimerService` interlocks are tracked in XFAIL #3 above). | `desktop/lib/widgets/method_widget.dart`, `api/engineservice/router.py`, `api/servoservice/router.py`, `api/secservoservice/router.py`, `api/mainservice/router.py` | Require explicit two-step operator confirmation in UI (while keeping `ABORT` single-click), per-service `asyncio.Lock` arbitration, and a latched `ABORT` state in the backend. |
| Event-Loop Latency | **Medium** | **Blocking synchronous `open()` + `os.fsync()` on the `asyncio` event loop.** `write_row_to_csv()` runs synchronous file I/O and `os.fsync()` directly inside the event loop at 10 Hz (`0.1 s`), stalling SOME/IP UDP reception and Socket.IO broadcasts on Raspberry Pi SD cards. | `api/save_to_file/router.py` (`write_row_to_csv`) | Offload disk writes/fsync to a dedicated background thread (`asyncio.to_thread` / bounded queue) and keep an open file handle with periodic batched fsync. |
| Observability | **Medium** | **Loguru `%s` format strings drop diagnostic arguments across routers and Socket.IO handlers.** `api/common.py`, `proxy/parsers/gen_api.py`, and generated routers/Socket.IO modules pass printf `%s` strings to `loguru` (which expects `{}`), silently dropping RPC results, hex payloads, and return codes. | `api/common.py`, `proxy/parsers/gen_api.py`, `api/*/{router,socketio}.py` | Convert all `%s` format calls to `{}` and add a unit regression test asserting zero literal `%s` in captured Loguru records. |

---

## 5. Extending Tests When Adding the 9 Flight Computer Services to the UI

Currently, all **17 SOME/IP services** are active in `api/app.py` and routed in `desktop/nginx/nginx.conf.template`, while `desktop/lib/data/services_config.dart` only exposes the **8 Engine / GSE services** in the Flutter UI:

- **Already in UI (8):** `EngineService`, `EnvApp`, `ServoService`, `FileLoggerApp`, `SecServoService`, `SysStatService`, `SecEnvApp`, `PrimerService`
- **Pending UI integration (9 Flight Computer services):**
  1. `FcRadioService` (ID `545`)
  2. `RadioService` (ID `530`)
  3. `EnvAppFc` (ID `529`)
  4. `FcSysStatService` (ID `523`)
  5. `FcFileLoggerApp` (ID `531`)
  6. `GPSService` (ID `519`)
  7. `MainService` (ID `521`)
  8. `RecoveryService` (ID `520`)
  9. `ApogeeDetectService` (ID `555`)

When wiring each Flight Computer service (or a redesigned operator dashboard) into the Flutter UI during the rewrite, extend tests across all four layers:

1. **Wire & Contract (`tests/unit`):**
   - Verify the service's `service_id`, method IDs, event IDs, and struct byte layouts match `system_definition/someip/fc/.../service.json` (note: `FcRadioService`, ID `545`, lives at `system_definition/someip/radio_service/service.json`).
   - Add unit tests for any sensor scaling or unit conversions (e.g., `EnvAppFc` temperatures, `GPSService` coordinates, `RecoveryService` / `MainService` state enums).
2. **Backend Integration & CSV (`tests/integration`):**
   - Confirm `srp-simulations` offers the service and `api.app` delivers every event over its Socket.IO namespace (`/<servicename>`) and every method over REST (`POST /<servicename>/<method>`).
   - Confirm the service's telemetry columns appear in `/save/data` and survive `/save/start` -> `/save/stop` -> `/save/download`.
   - For hazardous FC commands (`MainService`, `RecoveryService`, GSE fill valves on `FcRadioService`), add safety tests verifying auth, input validation, and interlock/timeout behavior.
3. **Flutter Unit & Widget Tests (`desktop/test`):**
   - Add the service entry to `desktop/lib/data/services_config.dart` (or the new typed service registry) and assert `serviceDefinitions` covers all expected service IDs, method names, and event names.
   - Add widget tests verifying read-only mode disables actuation controls, admin mode requires confirmation for hazardous actions, and live/stale formatting renders struct payloads cleanly (e.g., `BME280`, `IMU`, `GPS`, `RadioDataType`).
4. **Playwright Full-Stack E2E (`tests/e2e_web`) & Nginx (`nginx-validate`):**
   - Verify the service namespace is present in `desktop/nginx/nginx.conf.template` (and passes `nginx -t`).
   - Rebuild the web bundle (`make build-web-e2e`) and add a Playwright assertion verifying real simulated events from `srp-simulations` render in the browser DOM and method invocations round-trip cleanly through Nginx -> FastAPI -> SOME/IP -> simulator.
