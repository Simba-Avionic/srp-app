# SRP-App Testing Playbook

Ground-station verification guide for **SimLE Orzeł 7 (`srp-app`)**: the code generator, the generic Python SOME/IP proxy, the FastAPI REST & Socket.IO server, the CSV flight-data logger, the Flutter Desktop/Web UI, and the Nginx/Docker deployment. What the app should do is specified in [codegen.md](codegen.md).

---

## 1. Testing Pyramid

```
                         /\
                        /  \
                       /    \      Layer 5: Nginx & Docker Validation
                      / Nginx\     desktop/docker-entrypoint.sh, config.json escaping,
                     /--------\    nginx -t inside nginx:alpine, reverse-proxy routes
                    /          \
                   /  Playwright\  Layer 4: Full-Stack Web E2E (tests/e2e_web)
                  /  Chromium E2E\ Flutter Web + FastAPI/Socket.IO + real srp-simulations
                 /----------------\
                /   Flutter Unit & \ Layer 3: Frontend Verification (desktop/test)
               /    Widget Tests    \ flutter analyze, widget rendering, formatting, auth
              /----------------------\
             / Live SOME/IP           \ Layer 2: Backend Integration, Safety & Wire Contract
            /  Integration, CSV &      \ (tests/integration, tests/contract) real UDP multicast SD,
           /   Failure-Mode Suite       \ REST RPC, Socket.IO, CSV durability, golden recordings
          /------------------------------\
         /   Python Unit Tests            \ Layer 1: Fast Isolated Unit Tests (tests/unit)
        /    Codegen Rules & Codec         \ definition and overlay rules, manifest, codec,
       /____________________________________\ generated files vs. system_definition
```

### Pytest Markers (`pyproject.toml`)

Run focused slices with `pytest -m <marker>` (or target directories directly such as `pytest tests/unit`, `pytest tests/integration`, `pytest tests/e2e_web`):

| Marker | Scope | Requires live UDP / simulator? |
|--------|-------|-------------------------------|
| `unit` | Codegen rules, manifest, codec, settings, generated files vs. `system_definition` (`tests/unit`) | No |
| `integration` | Backend integration tests (`tests/integration`: live SOME/IP suites + Nginx/entrypoint checks) | Yes (except `nginx`) |
| `someip` | Live SOME/IP Service Discovery, event subscriptions, and RPC method calls | Yes |
| `safety` | Timeouts, auth, ECU disconnect and stop offers, malformed inputs, failure modes (`tests/integration/test_safety_and_failure_modes.py`, `tests/integration/test_ecu_stop_offer_someip.py`) | Yes |
| `csv` | `/save/*` lifecycle, column schema, crash durability, restart behavior (`tests/integration/test_csv_durability.py`) | Yes |
| `nginx` | Nginx route regex coverage, WebSocket headers, `docker-entrypoint.sh` (`tests/integration/test_nginx_and_docker_config.py`) | No (Docker optional) |
| `e2e_web` | Headless Chromium Playwright tests against built Flutter Web bundle (`tests/e2e_web`) | Yes |
| `slow` | Long-running reconnect, soak, or Chromium browser E2E scenarios | Yes |
| `contract` | Golden wire-contract recordings of REST, Socket.IO, CSV save and offline-ECU behaviour (`tests/contract`) | Yes |

---

## 2. Quick-Start Commands

### One-time host setup (Linux / Raspberry Pi)

1. Install Python 3.12+ development & test dependencies (`requirements-dev.txt` includes `requirements.txt`, which pins `someipy` to commit `095d168a0c3561da4648feffe5d3eecf8bcee581`, matching `srp-simulations`):

   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -r requirements-dev.txt
   .venv/bin/python -m playwright install --with-deps chromium
   ```

   Without Playwright's Chromium the E2E suite falls back to a system Chromium. A snap Chromium has its own `/tmp`, so if the checkout's real path (symlinks resolved) is under `/tmp`, it saves downloads where the tests cannot read them, and the CSV download test fails with `ENOENT`. To fix that, install Playwright's Chromium with the command above, or keep the checkout outside `/tmp`.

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

# Layer 1: Fast Python unit tests (seconds, no sockets)
make test-unit

# Layer 3: Flutter static analysis + Dart unit/widget tests
# (automatically runs `flutter pub get` when desktop/.dart_tool/package_config.json is absent)
make test-flutter

# Layer 2: Live SOME/IP integration, API, Socket.IO, CSV, safety, nginx
make test-integration

# Build the release Flutter Web bundle for E2E (same flags as desktop/Dockerfile)
make build-web-e2e

# Layer 4: Full-stack Playwright Chromium E2E (uses --timeout=180; requires desktop/build/web)
make test-e2e-web

# Full sequential verification pipeline (unit -> flutter -> integration -> build-web-e2e -> e2e-web)
make test-all
```

### Wire contract suite (`tests/contract`)

The contract suite records what the running backend does on the wire (REST, Socket.IO, CSV save, offline ECU) against the built-in simulator and compares it with the golden files in `tests/contract/golden/`. It needs the same loopback multicast setup as the integration tests. CI runs it in the integration job.

```bash
# Compare against the goldens
pytest tests/contract -m contract

# Re-record the goldens after a deliberate contract change, then review and commit the diff
python -m tests.contract.record
```

> **Tip:** `make test-all` rebuilds the Flutter Web bundle (`build-web-e2e`) right before `test-e2e-web` so it works on clean checkouts and never tests a stale bundle, and `Makefile` sets `.NOTPARALLEL:` for test targets so even explicit `make -j test-integration test-e2e-web` runs strictly sequentially, preventing UDP port collisions on SOME/IP SD (`30490`) and service client ports (`10319-10335`).

---

## 3. Repository Discovery (`system_definition` & `srp-simulations`)

`system_definition` is a git submodule of this repository. Fetch it with:

```bash
git submodule update --init system_definition
```

The integration and E2E suites run the SimBa board simulator (`Simba-Avionic/srp-simulations`) when a checkout is found, and otherwise a built-in simulator driven by `system_definition`. They also use the built-in simulator when the definition beside `srp-simulations` has a fixed-length array struct field (`["uint8", 768]`), because `srp-simulations` cannot load one yet, and log a warning naming the `srp-simulations` directory and the definition file, struct and field; `SRP_USE_BUILTIN_SIMULATOR=1` forces the built-in simulator. With `CI=true` the array field is the only fallback allowed: a missing or outdated `srp-simulations` checkout fails unless `SRP_USE_BUILTIN_SIMULATOR=1` asks for the built-in one. The contract suite always uses the built-in simulator. `srp-simulations` reads `../system_definition`, so place it next to this repository and link the submodule beside it:

```text
<workspace-parent>/
├── srp-app/              # this repository, with the system_definition submodule
├── srp-simulations/      # https://github.com/Simba-Avionic/srp-simulations
└── system_definition -> srp-app/system_definition
```

### Environment variable overrides

| Environment Variable | Default Auto-Discovery | Purpose |
|----------------------|------------------------|---------|
| `SRP_SIMULATIONS_DIR` | `../srp-simulations` | Path to the `srp-simulations` checkout launched by integration & E2E fixtures |
| `SYSTEM_DEFINITION_DIR` | the `./system_definition` submodule, else `../system_definition` | Path to a `system_definition` checkout containing `someip/**/*.json` |
| `SRP_LOGS_DIR` | `<repo>/logs` | Directory where `api/app.py` writes rotating `app_{time}.log` files (tests point it elsewhere to keep `<repo>/logs` clean) |
| `SRP_CSV_DATA_DIR` | `<repo>/desktop/data/csv` | Directory where `api/save_to_file/router.py` reads/writes `data.csv` |

With `CI=true` a missing `system_definition` fails the run instead of skipping the tests.

In GitHub Actions (`.github/workflows/ci.yml`) the jobs that need the definition check out srp-app with the submodule (`submodules: true`), so tests use the pinned commit. The integration and E2E jobs also check out `srp-simulations` at the commit pinned by `SRP_SIMULATIONS_REF` next to `srp-app` and symlink `system_definition` beside it. The `docker-build` job builds `proxy/Dockerfile` and `desktop/Dockerfile` without pushing, so a broken Dockerfile or a `pubspec.lock` that does not match `pubspec.yaml` fails the PR instead of the release. `tests/unit/test_ci_workflows.py` checks that a CI job always builds both images without pushing, and that the desktop image builds with the Flutter version the Flutter job tests and installs packages with `--enforce-lockfile`. Both repositories are public, so no secret is needed and fork PRs run every job.

Releases are gated on the same suite. Pushing a `vMAJOR.MINOR.PATCH` tag runs `.github/workflows/release-docker.yml`, which first runs the whole of `ci.yml` on the tagged commit (its `ci` job calls it through `workflow_call`, so every CI job runs, `docker-build` included). The proxy and desktop images (`:<version>`, `:v<version>` and `:latest`) are built and pushed only after every CI job passes; if one fails, no image is published. `tests/unit/test_ci_workflows.py` checks that every job that pushes an image needs the `ci` job and has no `if:` with a status function (`always()`, `!cancelled()`, `failure()`) that would let it run after CI failed.

---

## 4. Known Gaps (`XFAIL` Tracker)

Known defects and safety gaps are encoded as strict `@pytest.mark.xfail` tests (`xfail_strict = true` in `pyproject.toml`), so they show up in every run and fail with `XPASS` once fixed. Do not delete one: fix the defect and turn the test into a normal passing test.

| Area | Defect | Test | Items |
|------|--------|------|------:|
| Security | Actuation endpoints accept unauthenticated requests | `tests/integration/test_safety_and_failure_modes.py::TestSafetyUnderLoadAndValidation::test_actuation_endpoints_should_require_auth` | 9 |
| Security | `POST /save/reset` deletes the CSV without authentication | `tests/integration/test_safety_and_failure_modes.py::TestSafetyUnderLoadAndValidation::test_unauthenticated_destructive_save_reset_should_require_auth` | 1 |
| Pyrotechnic safety | A bare `{}` POST fires the parachute and primer commands; the confirm dialog exists only in the UI, the backend has no interlock | `tests/integration/test_safety_and_failure_modes.py::TestSafetyUnderLoadAndValidation::test_pyrotechnic_endpoints_should_require_auth_or_interlock` | 3 |

Fixed by the generated rewrite, and now ordinary tests: fail-fast 503 for an offline ECU, strict input validation (422), bool and payload-length checks in the codec, `SysStatType` as 3 × float32, the FcRadioService GSE methods and events, the ServoService event names, EnvAppFc board temperature scaling, a CSV column for every event, no duplicate CSV header after a restart, an empty environment variable (`SD_PORT=""`) falling back to `config.json` instead of crashing `proxy/app/settings.py`, event values cleared while their ECU is not offered (StopOffer or SD TTL lapsed) instead of the last value being served as live, an event value cleared once it is older than its `max_age_ms` in `srp_app.json` while the ECU keeps offering (a silent ECU, `TestSilentEcuStaleTelemetry`), and commands refused from a web page on another origin (CORS limited to `CORS_ALLOWED_ORIGINS`, 403 for a command or `/save/*` request whose `Origin` is not allowed, DNS rebinding included, and 415 for a command body not sent as `application/json`, which a browser would send cross-origin without a preflight).

---

## 5. Adding or Changing a Service

Services, methods and events come from `system_definition` and `srp_app.json` (see [codegen.md](codegen.md)); no test lists them by hand except where a literal is the point:

- Unit: add a row to the table test in `tests/unit/test_codegen_*.py` for each new rule.
- Integration and E2E: cases are built from `generated/system.json`, so a new method or event is covered automatically. The live telemetry integration test sends a generated value for any event that `HAND_WRITTEN_TELEMETRY_SCENARIO` does not list and checks the value served for every event. `tests/e2e_web/test_live_telemetry_e2e.py` needs one expected rendered value per event (a test fails until it is added), and `E2E_TELEMETRY_SCENARIO` in `tests/e2e_web/conftest.py` needs a value for it.
- Safety-relevant overlay content is written out as literals so a change to `srp_app.json` cannot quietly weaken it: the confirmed commands (`CONFIRMED_COMMANDS` in `tests/e2e_web/test_actuation_controls_e2e.py`) and the scaled values in `tests/integration/test_socketio_events_someip.py`.
- Rebuild the web bundle (`make build-web-e2e`) before running the E2E suite.

### What a definition change needs from a person

`make generate`, `make generate-check`, the Flutter checks and the web build need no edits for any of the changes below. What fails until a person edits test data:

| Change | Fails until edited | What to edit |
|---|---|---|
| New service, method or event | Wire contract (`rest`, `socketio`, `save`); E2E `test_every_manifest_event_has_a_telemetry_expectation` | Re-record the goldens (`python -m tests.contract.record`) and review the diff; add the event to `E2E_TELEMETRY_SCENARIO` and `LIVE_TELEMETRY_EXPECTATIONS`. |
| Rename of an event or a struct field | Unit `test_should_name_only_defined_events_and_struct_fields_when_a_test_scenario_is_written_by_hand`, which names each scenario entry that still uses the old name; the live tests that wait for that event; wire contract | Rename it in the scenarios the unit test names, then re-record the goldens. |
| New type for an existing event or field | The live tests and the E2E render that pin its value; wire contract (`socketio`) | Change the value in the scenarios and in the expected values next to them, then re-record the goldens. |
