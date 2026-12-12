# Orzeł 7 Ground Station (`srp-app`) — Final Code Quality, Verification & Rewrite Audit

**System:** SimLE Orzeł 7 Rocket Ground Station (`srp-app` — Python SOME/IP Proxy, FastAPI/Socket.IO Server, CSV Flight Logger, Flutter Web/Desktop UI, Nginx/Docker Edge)  
**Review Scope:** Multi-wave full-orchestration audit comparing 10 independent Wave 2 first-pass audits against 5 independent Wave 4 verification re-audits, grounded in live test execution and current workspace state.  
**Related Playbook:** [`docs/TESTING.md`](./TESTING.md)

---

## 1. Executive Readiness Verdict

| Assessment Dimension | Verdict | Summary |
|---|---|---|
| **Legacy Runtime for Live Static Fire / Flight** | **NO-GO** | Unauthenticated actuation endpoints, permissive wildcard+credentials CORS, unbounded `find_service()`/`call_method()` hangs, zero confirmation/interlocks on `LAUNCH`/`ARM`/pyrotechnics, silent `SysStatType` & `FcRadioService` wire drift, missing 4 services in CSV (including `ApogeeDetectService`), and no stale-telemetry indicator in the operator UI. |
| **Automated Test Pyramid as Rewrite Safety Net** | **GO** | **1,260+ automated checks** (**1,176 pytest** including **125 strict `XFAIL` contracts**, expanded Flutter unit/widget suites, plus live `nginx:1.27-alpine` container validation). **All 5 domains resolved 100% of Wave 2 & Wave 4 Critical/High blockers and Medium polish items** (**A-** / **A** readiness across the entire pyramid). |

### 1.1 Current Test Pyramid Coverage

| Layer | Suite / Location | Collected Checks | Current Status | Notes |
|---|---|---:|---|---|
| **Layer 1: Python Unit & Wire Contracts** | `tests/unit/test_someip_serialization.py` (793), `tests/unit/test_system_definition_contract.py` (193), `tests/unit/test_scaling_and_parsers.py` (38) | **1,024** | **933 passed, 91 xfailed** (~2.0 s) | Non-skippable in CI (`CI=true`); validates all 17 services, `*_dataclass.py` wire types, AST struct offsets, AST `event_callback` bindings, AST `api/app.py` lifespan/Socket.IO wiring, and dynamic parser execution. |
| **Layer 2: Live 17-Service SOME/IP, CSV & Safety Integration** | `tests/integration/test_api_methods_someip.py` (53), `tests/integration/test_safety_and_failure_modes.py` (40), `tests/integration/test_socketio_events_someip.py` (21), `tests/integration/test_csv_durability.py` (6) | **120** | **87 passed, 33 xfailed** | Exercises real UDP multicast SD (`224.224.224.245:30490`) + `srp-simulations`, all 17 services, exact byte-offset RPC assertions, concurrent ABORT load (true p95 < 250 ms), strict CSV timestamp monotonicity (`>`), cadence `[0.07, 0.35]s`, SIGTERM lifespan log verification via `read_app_logs()`, and strict safety contracts. |
| **Layer 3: Flutter Unit & Widget Suite** | `desktop/test/unit/*` (7 files) + `desktop/test/widget/*` (6 files) + `desktop/test/widget_test.dart` | **86+** | **All passing** (~4 s) | Covers `EventService`, `MethodService`, `MethodWidget` (all 7 valves + race guard), `EventWidget` (including disconnect/reconnect stale indicator), `AppShell`/`Sidebar` error & lock paths, `AdminLoginPage` `/config.json` load/retry UX, route-stack 26-socket disposal regression, `CsvDataScreen`, `MovingAverage`, `format_utils`, `AdminConfig`, `AdminSession`, `base.dart`, and backend/Flutter contract parity with centralized `resetAllAppTestState()`. |
| **Layer 4: Full-Stack Playwright Chromium E2E** | `tests/e2e_web/test_actuation_controls_e2e.py` (4), `test_live_telemetry_e2e.py` (3), `test_resilience_e2e.py` (3), `test_spectator_and_admin_e2e.py` (3), `test_csv_recording_e2e.py` (1) | **14** | **13 passed, 1 xfailed** | Live Chromium against release Flutter Web + `SrpWebProxyServer` + FastAPI/Socket.IO + `srp-simulations`. Enforces exact 26-WebSocket lifecycle, exact-once simulator RPC receipt, `--only-shell` headless fallback (`parents[2]`), and automatic failure artifacts (`failure.png`, `trace.zip`, `console.log`, log tails). |
| **Layer 5: Nginx & Docker Edge Validation** | `tests/integration/test_nginx_and_docker_config.py` + CI `nginx-validate` job (`nginx:1.27-alpine`) | **18** | **18 passed** | Isolated subprocess OpenAPI/Socket.IO inspection (zero `logs/` pollution), RFC 8259 control-char JSON escaping, `PROXY_UPSTREAM` validation, `0755` entrypoint check, and live `nginx -t` on pinned `nginx:1.27-alpine`. |
| **TOTAL** | **All 5 Pyramid Layers** | **1,262+** | **All passing, 125 strict `XFAIL`** | `xfail_strict = true` in `pyproject.toml`; every tracked defect fails loudly as `XPASS` the moment it is fixed. |

### 1.2 Audit Grade Progression (Wave 2 → Wave 4 → Final Post-Polish)

| # | Audit Domain (Wave 2 Reviews Consolidated) | Wave 2 Grade | Wave 4 Grade | Final Grade | Crit / High / Med Resolved? | Remaining Non-Blocking Backlog |
|---|---|---:|---:|---:|:---:|---|
| 1 | **SOME/IP Wire Contracts, Serialization, Codegen & Process/Network Test Harness** (Wave 2 `[0]`, `[1]`) | **D / C** | **A-** | **A** | **Yes (100%)** | 2 Low optional unit-test additions |
| 2 | **SOME/IP RPC, Socket.IO, CSV Durability, Safety & Backend Lifespan** (Wave 2 `[2]`, `[3]`, `[4]`, `[5]`) | **C / C / C / D** | **A-** | **A** | **Yes (100%)** | 0 |
| 3 | **Flutter Production Code & Unit/Widget Tests** (Wave 2 `[6]`, `[7]`) | **D / C** | **B** | **A-** | **Yes (100%)** | 0 |
| 4 | **Full-Stack Playwright Chromium E2E Suite** (Wave 2 `[8]`) | **C** | **A-** | **A** | **Yes (100%)** | 0 |
| 5 | **CI/CD Workflow, Nginx/Docker Validation, Tooling & Docs** (Wave 2 `[9]`) | **D** | **B+** | **A-** | **Yes (100%)** | 0 |

---

## 2. Production Defects Fixed During Test Hardening

Hardening the 5-layer test pyramid directly exposed and resolved **14 real production defects** across the Python backend, Flutter ground-station UI, and Docker/Nginx edge layer:

| # | Subsystem & Exact File(s) | Root Cause | Production Fix Applied | Regression Test(s) Guarding Fix |
|---|---|---|---|---|
| 1 | **SOME/IP Double SD Attachment Storm**<br>`proxy/app/services/*.py` (all 17 managers), `proxy/parsers/json_to_service_class.py` | Every generated service manager called `self.service_discovery.attach(self.instance)` **twice** (before and after `subscribe_eventgroup()`), causing duplicate SD observer registrations and duplicate offer/subscription event storms on the asyncio event loop. | Removed the redundant premature `attach()` call in `proxy/parsers/json_to_service_class.py` and across all 17 `proxy/app/services/*.py` managers so `attach()` runs once after `register_callback()` and `subscribe_eventgroup()`. | `tests/unit/test_scaling_and_parsers.py` (generated service execution), all live 17-service tests in `tests/integration/test_socketio_events_someip.py` and `tests/integration/test_api_methods_someip.py`. |
| 2 | **`MainService.SetMode` Runtime `NameError`**<br>`proxy/app/services/mainservice.py`, `proxy/parsers/json_to_service_class.py` | `system_definition` named the method `setMode` (camelCase); the parser capitalized the Python method to `SetMode` and the dataclass to `SetModeIn`, but emitted `setModeIn()` inside `SetMode()`, causing an immediate `NameError` on every Flight Computer mode command. | Fixed `json_to_service_class.py` (`{orig_name}In()` → `{method_name}In()`) and patched `proxy/app/services/mainservice.py` to instantiate `SetModeIn()`. | `tests/unit/test_scaling_and_parsers.py` (lowercase `setMode` codegen + live execution), `tests/integration/test_api_methods_someip.py` (`MainService.SetMode` live RPC). |
| 3 | **FastAPI Lifespan Shutdown Crash, Orphaned CSV `save_task` & Log/CSV Path Isolation**<br>`api/app.py`, `api/save_to_file/router.py` | (a) Lifespan called `await sd_instance.shutdown()` (`someipy`'s SD object only exposes synchronous `sd_instance.close()`), throwing `AttributeError` on every shutdown; (b) active CSV `save_task` was never stopped or flushed during shutdown, risking truncated flight CSVs; (c) an exception in one cancelled service task aborted awaiting remaining tasks and skipped `sd_instance.close()`; (d) `api/app.py` and `api/save_to_file/router.py` hardcoded repo-tree paths, polluting `logs/` and `desktop/data/csv/data.csv`. | Wrapped `yield` in `try/finally`: calls `await stop_collecting()` first, cancels/awaits all 17 service tasks with per-task `CancelledError`/`Exception` guards, and unconditionally calls `sd_instance.close()` in its own `try/except`. Added `SRP_LOGS_DIR` and `SRP_CSV_DATA_DIR` environment overrides. | `tests/integration/test_csv_durability.py` (SIGTERM graceful shutdown flush + `_snapshot_repo_csv()` byte-for-byte repo check), `tests/integration/test_nginx_and_docker_config.py` (zero `logs/` pollution check). |
| 4 | **Flutter Navigator 26-WebSocket Route-Stack Leak**<br>`desktop/lib/main.dart`, `desktop/lib/views/app_shell.dart`, `desktop/lib/views/admin_login_page.dart` | Navigating between Spectator (`/`), Login (`/admin`), and Admin used `Navigator.pushNamed()` and default multi-segment initial route generation, leaving entire `AppShell` trees mounted beneath the top route — leaking **26 live WebSockets and 26 × 10 Hz polling loops per login/cancel cycle**. | Overrode `onGenerateInitialRoutes` in `main.dart` (single initial route), forwarded `settings: settings` on `MaterialPageRoute`, set `automaticallyImplyLeading: false` in `AppShell`, and replaced all 6 transitions (`AppShell` login/logout + all 4 `AdminLoginPage` transitions) with `pushNamedAndRemoveUntil(..., (_) => false)`. | `tests/e2e_web/test_resilience_e2e.py` (strict 0 WS on login, exact `== 26` on `AppShell` across cancel + 3 login/logout cycles, `total_opened - total_closed == 26`) + `desktop/test/widget_test.dart` & `app_shell_and_sidebar_test.dart` (26-socket disposal & `!Navigator.canPop()` regression tests). |
| 5 | **`EventWidget.dispose()` Socket Leak & Post-Dispose `setState`**<br>`desktop/lib/widgets/event_widget.dart` | `EventWidget` never overrode `dispose()` to tear down its `EventService` socket and called `setState()` without a `mounted` guard, leaking WebSockets and throwing post-dispose exceptions when unmounted. | Added `dispose()` calling `_eventService.dispose()` and added `if (!mounted) return;` inside the `onEventResponse` callback. | `desktop/test/widget/event_widget_test.dart` (`FakeEventService.emitLateEventAfterDispose` genuinely fires post-unmount callback; verifies `dispose()` invoked). |
| 6 | **`EventService` Reconnect Duplicate-Polling Loop, `autoConnect` Race, `null -> "null"` Corruption & Release Log Flood**<br>`desktop/lib/services/event_service.dart` | Reconnecting spawned overlapping `while (_isConnected)` polling loops without cancelling prior loops; default `autoConnect` raced with `onConnect` handler registration; JSON `null` values stringified to literal `"null"`; unguarded `print`/`debugPrint` flooded release consoles at 260 Hz; `disconnect()` and `dispose()` were conflated. | Switched to `disableAutoConnect()` + `enableForceNew()`, added monotonic `_pollGeneration` guard cancelling stale polling loops, mapped `null` → `'-'`, supported `Map<dynamic, dynamic>`, gated logs behind `kDebugMode`, separated reconnectable `disconnect()` from permanent `dispose()`, and exposed `onConnectionStateChanged()`. | `desktop/test/unit/event_service_test.dart` (275-line dedicated unit suite), `tests/e2e_web/test_live_telemetry_e2e.py` (asserts zero literal `"null"` in DOM). |
| 7 | **`MethodWidget` Out-of-Order RPC Overwrite, Unbounded HTTP Timeout & Nested Semantics**<br>`desktop/lib/widgets/method_widget.dart`, `desktop/lib/services/method_service.dart` | Slow earlier RPC replies (e.g., delayed `ARM`/`LAUNCH`) could overwrite the UI result of a newer `ABORT` response; `MethodService` had no HTTP timeout and double-wrapped non-200 errors; nested Semantics created duplicate accessible buttons/textboxes; valve buttons overflowed narrow widths. | Added monotonic `_requestSeq` guard in `MethodWidget` (ignoring stale responses/errors); enforced 10 s `defaultTimeout` and JSON object validation in `MethodService`; switched to single-node `Semantics` (`excludeSemantics: true` / `ExcludeSemantics`) and `Wrap` layout for valves. | `desktop/test/widget/method_widget_test.dart` (all 7 valves, out-of-order concurrency, network errors, invalid JSON, mid-flight unmount), `desktop/test/unit/method_service_test.dart`. |
| 8 | **`MovingAverage` NaN/Infinity Poisoning & `format_utils` Edge Crashes**<br>`desktop/lib/utils/moving_average.dart`, `desktop/lib/utils/format_utils.dart` | `MovingAverage` accepted `windowSize <= 0` and non-finite `NaN`/`Infinity` samples (permanently poisoning the 40-sample pressure buffer); `formatDisplayValue` mishandled `NaN`, `Infinity`, `-0.0`, and int64-precision bounds. | Validated `windowSize > 0` and `value.isFinite` in `MovingAverage` (throwing `ArgumentError`); hardened `parseNumericValue` and `formatDisplayValue` against non-finite values, `-0.0`, and `_maxSafeIntDouble` overflow. | `desktop/test/unit/moving_average_test.dart`, `desktop/test/unit/format_utils_test.dart`, `desktop/test/widget/event_widget_test.dart`. |
| 9 | **`AdminConfig` Transient-Error Permanent Lock & `AdminSession` Storage Leak**<br>`desktop/lib/config/admin_config.dart`, `desktop/lib/services/admin_session.dart` | `AdminConfig.load()` latched `_loaded = true` *before* awaiting `GET /config.json`, so a single transient network blip or HTTP 500 permanently downgraded the admin password to `'srp-admin'` until page reload, and concurrent callers raced. `AdminSession.resetForTest()` did not clear web `sessionStorage`. | Coalesced concurrent calls via `_pendingLoad` (cleared in `finally`) and latched `_loaded = true` only on HTTP 200 valid JSON `Map`; updated `AdminSession.resetForTest()` to call `clearAdminSession()`. | `desktop/test/unit/admin_session_and_config_test.dart` + `desktop/test/widget/admin_login_page_test.dart` (live `MockClient` load, transient 500 fallback + retry, Enter submit, visibility toggle, back arrow, auto-redirect). |
| 10 | **`AppShell` / `Sidebar` / `CsvDataScreen` & `base.dart` Reliability**<br>`desktop/lib/views/app_shell.dart`, `desktop/lib/widgets/sidebar_widget.dart`, `desktop/lib/widgets/csv_data_screen.dart`, `desktop/lib/services/base.dart` | `AppShell.toggleSaving()` lacked an in-flight guard and swallowed non-200 errors on `/save/stop`; `Sidebar` swallowed `/save/data` errors and opened an empty table; `CsvDataScreen` overflowed `RenderFlex` on 65+ production CSV columns and crashed on non-string headers; `base.dart` failed on `file://` desktop URIs. | Added `_isTogglingSave` + non-200 SnackBar in `AppShell`; added `_isLoadingCsv` + error SnackBar in `Sidebar`; made `CsvDataScreen` horizontally scrollable (130 px min column width) with ragged-row/non-string-header normalization and `!listEquals` in `shouldRebuild`; added `resolveApiBaseUrl` / `normalizeApiUrl` in `base.dart`. | `desktop/test/widget/csv_data_screen_test.dart`, `desktop/test/unit/base_url_test.dart`, `desktop/test/widget/app_shell_and_sidebar_test.dart` (lock & HTTP 500/network SnackBar coverage). |
| 11 | **`docker-entrypoint.sh` JSON Escaping, Injection Risk & Non-Executable Bit**<br>`desktop/docker-entrypoint.sh` | File mode was `100644` (non-executable, breaking `ENTRYPOINT` in `nginx:1.27-alpine`); `sed` escaping corrupted `/config.json` on `\r`, `\n`, `\t`, or ASCII control chars (silently reverting password to `'srp-admin'`); `PROXY_UPSTREAM` was unvalidated before `envsubst`. | Set git mode to `100755`; replaced `sed` with BusyBox-compatible POSIX `awk` reading `ENVIRON["ADMIN_PASSWORD"]` for full RFC 8259 escaping (`\\`, `\"`, `\b`, `\f`, `\n`, `\r`, `\t`, `\u0001`–`\u001f`); rejected `PROXY_UPSTREAM` containing whitespace, `;`, `{`, or `}`. | `tests/integration/test_nginx_and_docker_config.py` (18 tests) + CI `nginx-validate` job inside `nginx:1.27-alpine`. |
| 12 | **`nginx.conf.template` `/config.json` Caching, 24 h REST Timeout & WS Headers**<br>`desktop/nginx/nginx.conf.template` | `/config.json` had no `Cache-Control: no-store` header (allowing stale password caching); REST RPC proxy used `proxy_read_timeout 86400` (24 hours); `location /socket.io/` omitted `X-Real-IP`/`X-Forwarded-For`/`X-Forwarded-Proto`; security headers were absent. | Added dedicated `location = /config.json` with `Cache-Control: no-store, no-cache, must-revalidate` + `nosniff` + `SAMEORIGIN`; tightened REST `proxy_read_timeout` to `60s`; added full forwarded headers to `/socket.io/` (keeping `86400` for WS). | `tests/integration/test_nginx_and_docker_config.py` + CI `nginx-validate` (`nginx -t`). |
| 13 | **Legacy Manual Test Scripts Cleanup**<br>`proxy/app/testing/engine_tests.py`, `proxy/app/testing/env_test.py` | Stale `StartOut` imports crashed immediately, `EnvApp` event IDs were wrong, direct execution failed with `ModuleNotFoundError`, `stop_offer()` could skip `service_discovery.close()` on `CancelledError`, `SetMode` didn't validate payload length, and `env_test.py` flooded 900 datagrams/s with positive-only temps. | Fixed imports, aligned all 9 `EnvApp` event IDs, added direct-run path/env overrides, wrapped cleanup against `CancelledError`, enforced `len == 1` (`E_MALFORMED_MESSAGE`) on `SetMode`, and updated `env_test.py` to realistic negative/positive `Sint16` at 10 Hz. | `tests/unit/test_scaling_and_parsers.py` (import & handler unit tests for both scripts). |

---

## 3. Prioritized Rewrite Roadmap (`P0` → `P1` → `P2`)

All **125 collected `@pytest.mark.xfail(strict=True)` tests** across the suite are mapped 1-to-1 to milestones below. Because `xfail_strict = true` is enabled in `pyproject.toml`, **each milestone is automatically verified when its mapped `XFAIL` tests flip to `XPASS` and are promoted to strict passing assertions**.

### Summary Reconciliation of All 125 Strict `XFAIL` Contract Tests

| Priority | Milestone | Mapped Strict `XFAIL` Items |
|---|---|---:|
| **P0.1** | Server-side RBAC/Auth, Removal of `/config.json` & CORS Allowlist | **9** |
| **P0.2** | Bounded `find_service()` / `call_method()` Timeouts & `CancelledError` Re-raise | **1** |
| **P0.3** | Confirmation/Interlocks, Command Arbitration & ABORT-Priority Latch | **3** |
| **P0.4** | Telemetry Freshness Timestamps & ECU-Offline Staleness Indicators | **1** |
| **P0.5** | Strict REST/Wire Input Validation (`422`), Exact Payload Lengths, Struct/Void `serialize()` & `api/common.py` | **96** |
| **P0.6** | Wire Schema Drift Reconciliation (`SysStatType`, `FcRadioService`, `ServoService`) | **11** |
| **P1.2** | Session-Rotated CSV / Restart Header Integrity | **1** |
| **P1.3** | All 17 Services in CSV Recorder (Single Registry) | **1** |
| **P1.4** | `EnvAppFc` Board Temperature SI Scaling | **1** |
| **P1.5** | `settings.py` Empty Env Fallback (plus Loguru `%s` → `{}` & Lifespan Logging) | **1** |
| **TOTAL** | **Complete `pytest --collect-only` Reconciliation** | **125** |

---

### P0 — Safety & Launch-Critical Blockers (Mandatory Before Any Static Fire)

#### P0.1 — Server-Side RBAC / Authentication, Removal of Plaintext `/config.json`, & CORS Tightening
- **Risk:** All 16 actuation RPC routes and destructive `POST /save/reset` accept unauthenticated HTTP requests on port `5000`. `CORSMiddleware` combines `allow_origins=["*"]` with `allow_credentials=True`, reflecting arbitrary malicious `Origin` headers and enabling drive-by cross-origin rocket actuation. `desktop/docker-entrypoint.sh` serves `ADMIN_PASSWORD` in plaintext at `/config.json` for client-side-only checking.
- **Required Implementation:**
  1. Implement server-side session/token authentication (`Operator` vs `Spectator` RBAC) enforced via FastAPI dependency injection on every mutating route (`/engineservice/*`, `/servoservice/*`, `/secservoservice/*`, `/primerservice/*`, `/recoveryservice/*`, `/mainservice/*`, `/fileloggerapp/*`, `/fcfileloggerapp/*`, `/fcradioservice/*`, `/save/start`, `/save/stop`, `/save/reset`).
  2. Delete `/config.json` password delivery from `desktop/docker-entrypoint.sh`, `nginx.conf.template`, and `desktop/lib/config/admin_config.dart`; fail closed in UI on auth/config errors instead of falling back to `'srp-admin'`.
  3. Replace `allow_origins=["*"]` in `api/app.py` with an explicit operator-configured origin allowlist (`SRP_CORS_ORIGINS`).
- **Mapped Strict `XFAIL` Contracts (9 items):**
  - `tests/integration/test_safety_and_failure_modes.py::TestSafetyUnderLoadAndValidation::test_actuation_endpoints_should_require_auth` (**7** parametrized endpoints)
  - `tests/integration/test_safety_and_failure_modes.py::TestSafetyUnderLoadAndValidation::test_cors_should_reject_evil_origin_for_cross_origin_actuation` (**1**)
  - `tests/integration/test_safety_and_failure_modes.py::TestSafetyUnderLoadAndValidation::test_unauthenticated_destructive_save_reset_should_require_auth` (**1**)

#### P0.2 — Bounded `find_service()` & `call_method()` Timeouts, `CancelledError` Re-raise & Lifespan Bind Readiness
- **Risk:** Generated `find_service()` in all 17 `proxy/app/services/*.py` managers loops forever (`while not self.instance.service_found(): await asyncio.sleep(0.5)`) and **swallows `asyncio.CancelledError` with `return`**, causing cancelled actuation RPCs to fall straight into `self.instance.call_method(...)`! Neither `find_service()` nor `call_method()` enforces an explicit timeout, hanging HTTP workers indefinitely when an ECU is offline or blackholed. Additionally, `api/app.py` starts all 17 `setup_manager()` binds as fire-and-forget tasks, so `GET /save/status` returns `200 OK` even when UDP binds fail (`Errno 98`).
- **Required Implementation:**
  1. Re-raise `asyncio.CancelledError` unconditionally in `find_service()`; guard `self.instance is not None` before calling `call_method()`.
  2. Enforce explicit bounded timeouts on discovery (`e.g., 2.0 s`) and `call_method()` (`e.g., 3.0 s`), returning structured HTTP `503 Service Unavailable` (ECU undiscovered) or `504 Gateway Timeout` (ECU unresponsive).
  3. Await all 17 `setup_manager()` UDP socket binds inside `api/app.py` lifespan before `yield`, expose a true `/health/ready` endpoint, and close `_someip_endpoint` UDP sockets in every manager shutdown path (working around `someipy`'s `ClientServiceInstance.close()` leak).
- **Mapped Strict `XFAIL` Contracts (1 item):**
  - `tests/integration/test_safety_and_failure_modes.py::TestOfflineEcuFaultInjection::test_offline_ecu_should_fail_fast_with_503_or_504` (**1**)

#### P0.3 — Operator Confirmation, Arming/Pyrotechnic Interlocks & ABORT-Priority Latch
- **Risk:** Clicking `EngineService.SetMode` (`ARM` / `LAUNCH`), propellant valves (`ServoService` / `SecServoService`), `PrimerService.StartPrime`, `MainService`, or pyrotechnic `RecoveryService` immediately transmits UDP actuation packets on a single unconfirmed click/void `POST {}` with no state-machine guard, concurrency arbitration, or ABORT latch.
- **Required Implementation:**
  1. Enforce server-side two-step confirmation / arming-token interlocks for pyrotechnic (`RecoveryService`, `PrimerService`) and hazardous state transitions (`ARM`, `LAUNCH`, main propellant valves), plus matching UI confirmation modals with high-contrast visual distinction — while keeping **`ABORT` (64) single-click, zero-modal, highest priority**.
  2. Add per-service `asyncio.Lock` command arbitration and a latched `ABORT` state that immediately rejects concurrent `ARM`/`LAUNCH`/open-valve commands until explicitly cleared by an authorized operator.
- **Mapped Strict `XFAIL` Contracts (3 items):**
  - `tests/integration/test_safety_and_failure_modes.py::TestSafetyUnderLoadAndValidation::test_pyrotechnic_endpoints_should_require_auth_or_interlock` (**3** parametrized pyrotechnic endpoints)

#### P0.4 — Telemetry Freshness Timestamps & ECU-Offline Staleness Indicators
- **Risk:** Backend service managers cache the last received sensor value indefinitely (`self.<event>`) with no receive timestamp or SD TTL expiry. On the frontend, `EventWidget` never subscribes to `EventService.onConnectionStateChanged()`. If an ECU loses power or network link, operators continue seeing frozen "nominal" pressures and valve states with zero warning.
- **Required Implementation:**
  1. Record monotonic + UTC receive timestamps per event in every service manager and track SOME/IP service offer/TTL liveness.
  2. Emit structured telemetry envelopes (`{value, received_at_utc, age_ms, stale, ecu_connected}`) over Socket.IO, flagging `stale: true` past the SD TTL / freshness threshold.
  3. Wire `EventService.onConnectionStateChanged()` and backend `stale` flags into `EventWidget` with unmistakable visual offline/stale badges and warning styling.
- **Mapped Strict `XFAIL` Contracts (1 item):**
  - `tests/integration/test_safety_and_failure_modes.py::TestEcuDisconnectStaleTelemetry::test_disconnected_ecu_should_detect_stale_telemetry` (**1**)
  - *UI transport staleness resolved:* `EventWidget` now subscribes to `EventService.onConnectionStateChanged()` to flag disconnected sockets; backend SD-TTL freshness metadata remains a `P0.4` rewrite item.

#### P0.5 — Strict Wire & REST Input Validation (`422`), Exact `structs.py` Payload Lengths, Struct/Void `serialize()` & `api/common.py`
- **Risk:**
  - `Bool.from_json()` uses Python `bool()`, so `"false"`, `"False"`, and `"0"` silently serialize on the wire as `True` (`0x01`), potentially **opening a propellant valve when commanded closed**!
  - `someipy.serialization.Bool.deserialize()` ignores non-`0x00`/`0x01` wire bytes (`0x02..0xFF`), leaving stale values intact.
  - Routers accept untyped `dict = Body(...)` and cast with `int()`, silently truncating `3.9` → `3` (`LAUNCH`), coercing `True` → `1`, accepting domain-invalid mode integers (`99`), and returning HTTP `500` instead of `422` on bad payloads — *after* waiting on `find_service()`.
  - `proxy/app/dataclasses/structs.py` slices `payload[start:end]` without checking `len(payload) == EXPECTED_SIZE`, silently turning 12-byte `float32` `SysStatType` packets into garbage 3-byte `Uint8` integers (`[0, 0, 42]`).
  - All 8 structs lack `serialize()`/`__len__()` and all 7 void payloads crash with `AttributeError` on `.serialize()`.
  - `api/common.py:process_method_result()` falls through and returns `None` (HTTP `200 OK` with body `null`) on unexpected SOME/IP `MessageType` values and omits `return_code` on `MessageType.ERROR`.
- **Required Implementation:**
  1. Replace untyped `Body(...)` across all routers with strict Pydantic v2 models (`StrictInt`, `StrictBool`, `IntEnum` domain bounds) validating **before** `find_service()` and returning HTTP `422`.
  2. Replace `bool()`/`int()` in `json_to_dataclass.py` with strict parsers (`parse_bool`, strict integer check); reject non-0/1 wire bytes in `Bool.deserialize()`.
  3. Enforce `if len(payload) != EXPECTED_SIZE: raise ValueError(...)` in every struct and fixed-size `deserialize()`; implement `serialize()` / `__len__()` on all 8 structs and all 7 void payload classes.
  4. Add an explicit `else:` branch in `api/common.py:process_method_result()` returning HTTP `502 Bad Gateway` with diagnostic `message_type` and include `return_code` on `MessageType.ERROR`.
- **Mapped Strict `XFAIL` Contracts (96 items):**
  - `tests/unit/test_someip_serialization.py::test_bool_payload_from_json_falsy_strings_should_serialize_false` (**54**)
  - `tests/unit/test_someip_serialization.py::test_struct_wrapper_serialize_should_match_wire_layout` (**9**)
  - `tests/unit/test_someip_serialization.py::test_struct_oversized_payload_must_raise_value_error` (**8**)
  - `tests/unit/test_someip_serialization.py::test_void_payload_serialize_should_return_empty_bytes` (**7**)
  - `tests/unit/test_someip_serialization.py::test_bool_deserialize_rejects_non_binary_wire_bytes` (**2**)
  - `tests/integration/test_safety_and_failure_modes.py::TestSafetyUnderLoadAndValidation::test_domain_invalid_float_and_bool_inputs_should_return_422` (**8**)
  - `tests/integration/test_safety_and_failure_modes.py::TestSafetyUnderLoadAndValidation::test_bad_input_should_return_http_422` (**7**)
  - `tests/unit/test_scaling_and_parsers.py::test_process_method_result_unexpected_message_type_should_not_return_none` (**1**)

#### P0.6 — Avionics Firmware & `system_definition` Wire Schema Drift Reconciliation
- **Risk:** Three active wire/naming divergences exist between `srp-app`, `system_definition`, and `srp-simulations`:
  1. **`SysStatType` (Service 522):** `system_definition` and `srp-simulations` transmit **12 bytes (`3× float32`)**, whereas `proxy/app/dataclasses/structs.py` was hand-patched to **3 bytes (`3× Uint8`)**, silently corrupting CPU/RAM/disk health telemetry.
  2. **`FcRadioService` (Service 545):** Missing 2 GSE fill-valve RPC methods (`SetGSEOxidizerFillValve`, `SetGSEPFSFillValve`), 3 GSE pressure/mass events (`32770`–`32772`), its FastAPI router, and router registration in `api/app.py`.
  3. **`ServoService` (Service 525):** Events `32772` & `32773` dropped the `"Valve"` suffix (`newPressureFeedMainEvent` / `newPressureFeedVentEvent` instead of `newPressureFeedMainValveEvent` / `newPressureFeedVentValveEvent`) across `servoservice.py`, `servoservice_dataclass.py`, `api/servoservice/socketio.py`, and `desktop/lib/data/services_config.dart`.
- **Required Implementation:** Confirm canonical wire layouts with the avionics firmware team, update `system_definition` if firmware differs, and regenerate `structs.py`, `FcRadioService`, `ServoService`, routers, Socket.IO namespaces, and Flutter service definitions from the single canonical schema.
- **Mapped Strict `XFAIL` Contracts (11 items):**
  - `tests/unit/test_system_definition_contract.py::test_structs_wire_types_and_order_match_system_definition` (`[SysStatType]`, **1**)
  - `tests/integration/test_socketio_events_someip.py::TestTelemetry17Services::test_sysstatservice_float32_contract_drift` (**1**)
  - `tests/e2e_web/test_live_telemetry_e2e.py::test_sysstatservice_renders_exact_float32_telemetry_e2e` (**1**)
  - `tests/unit/test_system_definition_contract.py` `FcRadioService` suite (**6** items: `test_api_app_ast_includes_routers_for_rpc_services`, `test_api_router_matches_service_methods_and_deserialization_classes`, `test_service_dataclass_event_wire_types_match_system_definition`, `test_service_dataclass_method_wire_types_match_system_definition`, `test_service_event_ids_match_system_definition`, `test_service_methods_match_system_definition`)
  - `tests/unit/test_system_definition_contract.py` `ServoService` drift (**2** items: `test_service_dataclass_event_wire_types_match_system_definition[ServoService]`, `test_servoservice_pressure_feed_event_names_match_system_definition`)

---

### P1 — Telemetry Integrity, Calibration Durability & Observability

#### P1.1 — Non-Blocking Batched/Threaded CSV Recorder & State-Machine Locking
- **Defect:** `api/save_to_file/router.py` runs synchronous `open()` + `os.fsync()` directly on the `asyncio` event loop at 10 Hz (blocking SOME/IP UDP reception and Socket.IO broadcasts on Raspberry Pi SD cards), suffers from lifecycle races (`stop` + `start` can spawn dual writers; `stop` + `reset` can write headerless rows; unsynchronized reads/downloads cause torn reads/TOCTOU 500s), fails silently on disk-full/IO errors while the UI still displays "Recording", and loads entire CSV files into RAM on `/save/data`.
- **Required Implementation:** Replace module globals with an injectable `TelemetryRecorder` class using a lifecycle `asyncio.Lock`, a dedicated background writer thread with an open file handle and periodic batched `fsync` (e.g., every 1 s or 10 rows), monotonic 10 Hz scheduling, UTC ISO-8601 + monotonic sequence columns, flattened scalar columns (no Python list `repr()` cells), HTTP `409 Conflict` on reset-while-recording, paginated `/save/data`, and surfaced recorder error/health state.

#### P1.2 — Session-Rotated CSV Files (Eliminating Restart Duplicate Headers)
- **Defect:** `first_write = True` is an in-memory boolean that appends a duplicate header row mid-file whenever the backend restarts with an existing `data.csv`; `POST /save/reset` permanently `os.remove()`s flight data.
- **Required Implementation:** Write per-session timestamped immutable CSV files (e.g., `flight_<utc_timestamp>.csv`) with a manifest endpoint, or check file existence/size under the writer lock before emitting headers.
- **Mapped Strict `XFAIL` Contracts (1 item):**
  - `tests/integration/test_csv_durability.py::test_server_restart_with_existing_csv_does_not_duplicate_header` (**1**)

#### P1.3 — Complete 17-Service CSV Coverage from Single Service Registry
- **Defect:** `api/save_to_file/router.py` hardcodes only 13 of 17 managers, silently dropping `ApogeeDetectService`, `RadioService`, `FcRadioService`, and `FileLoggerApp` from recorded flight telemetry.
- **Required Implementation:** Derive the recorder's manager list from the same single 17-service registry used by `api/app.py` lifespan and Socket.IO registration, replacing brittle `dir(manager)` / `startswith("get")[4:]` reflection with explicit schema-derived column descriptors.
- **Mapped Strict `XFAIL` Contracts (1 item):**
  - `tests/integration/test_csv_durability.py::TestCsvRecordingLifecycle::test_csv_includes_apogee_radio_fcradio_and_filelogger_columns` (**1**)

#### P1.4 — `EnvAppFc` Board Temperature SI Scaling Verification
- **Defect:** `proxy/app/services/envappfc.py` stores raw `int16` counts for `newBoardTempEvent_1..3` while `EnvApp` and `SecEnvApp` apply `temperature_from_raw()` (`raw / 10.0`).
- **Required Implementation:** Verify FC firmware scaling for `EnvAppFc` board temperatures, apply `temperature_from_raw()` via declarative calibration metadata (not hand-edited generated code), and lock with unit + live Socket.IO tests.
- **Mapped Strict `XFAIL` Contracts (1 item):**
  - `tests/integration/test_socketio_events_someip.py::TestTelemetry17Services::test_envappfc_board_temps_should_be_si_scaled` (**1**)

#### P1.5 — Loguru `%s` → `{}` Formatting, `create_app()` Factory, Stderr Logging & `settings.py` Empty-Env Guard
- **Defect:**
  - `loguru` uses `{}` formatting and ignores printf-style `%s` arguments, causing `api/common.py`, `proxy/parsers/gen_api.py`, all 8 routers, and all 17 Socket.IO handlers to log literal `"%s"` while **silently dropping RPC results, hex payloads, return codes, client SIDs, and exceptions** during flight anomalies.
  - `api/app.py` configures logging at module import time and strips stderr, blinding `docker logs` and `SrpBackendProcess.read_logs()` to `api.request`/`someipy` errors.
  - `proxy/app/settings.py:_get()` crashes with `ValueError` on empty-string environment variables (e.g., `SD_PORT=""` from `docker-compose` templates).
- **Required Implementation:** Convert every `%s` log call to `{}` across `api/common.py`, `gen_api.py`, and generated routers/Socket.IO modules (with a unit test asserting zero literal `%s` in captured Loguru output); refactor `api/app.py` into a `create_app()` factory that retains a stderr sink and calls `await loguru_logger.complete()` on shutdown; treat empty-string env vars as unset in `settings.py`.
- **Mapped Strict `XFAIL` Contracts (1 item):**
  - `tests/unit/test_scaling_and_parsers.py::test_settings_empty_env_vars_should_fallback_to_defaults` (**1**)

---

### P2 — Scalability, Architecture & Developer Experience

#### P2.1 — Multiplexed Server-Push Telemetry (Eliminating 26 × 10 Hz Client Polling Loops)
- **Current Bottleneck:** Each browser tab opens **26 independent Socket.IO WebSockets** (`enableForceNew()`) polling at 10 Hz (**260 RPC-like round-trips/sec per tab**). Four concurrent operator screens exceed 100 WebSockets and saturate Raspberry Pi CPU/event-loop budgets. In addition, `desktop/lib/main.dart` unconditionally calls `SemanticsBinding.instance.ensureSemantics()`, causing continuous 260 Hz Web Semantics DOM patching even when no screen reader or E2E runner is attached.
- **Target Architecture:** Consolidate telemetry onto **1 multiplexed WebSocket (or SSE/WebSocket broker)** with backend **event-driven push** (throttled/coalesced at configurable UI Hz, e.g., 10–20 Hz) carrying `{service, event, value, raw_value, received_at_utc, stale}`. Gate `ensureSemantics()` behind a compile-time flag (`const bool.fromEnvironment('ENABLE_SEMANTICS', defaultValue: false)`).

#### P2.2 — Raw + Configurable-Window Pressure Display (Eliminating Hidden 2–4 s Lag)
- **Current Bottleneck:** `EventWidget` silently applies a hardcoded `MovingAverage(40)` to all `*PressEvent*` channels. At 10 Hz polling, a 40-sample boxcar filter introduces a **2-second phase lag and 4-second step settling time** — hiding rapid over-pressure spikes or pressure-drop anomalies during hot-fire/pressurization!
- **Target Architecture:** Always display live unsmoothed instantaneous pressure alongside an optional, clearly labeled operator-configurable smoothing window (or sparkline/rolling-peak indicator), preserving raw values in both telemetry stream and CSV logs.

#### P2.3 — Flutter Web Wasm Readiness (`dart:html` → `package:web`)
- **Current Debt:** `desktop/lib/services/csv_download_web.dart:2` and `desktop/lib/services/admin_session_storage_web.dart:2` import deprecated `dart:html`, blocking Flutter Web Wasm compilation (forcing `--no-wasm-dry-run` in `Makefile` and `desktop/Dockerfile`).
- **Target Architecture:** Migrate both files to `package:web` + `dart:js_interop` and remove `--no-wasm-dry-run` from CI and `Dockerfile`.

#### P2.4 — Single Source of Truth Codegen Pipeline from `system_definition`
- **Current Debt:**
  - `desktop/lib/generate/generate_data.dart`, `proxy/parsers/json_to_dataclass.py`, and `proxy/parsers/json_to_service_class.py` hardcode `/home/krzysztof/rocket_test/...`.
  - Re-running `json_to_service_class.py` silently wipes out hand-patched `pressure_from_raw` / `temperature_from_raw` scaling in `envapp.py` and `secenvapp.py`.
  - `json_to_service_class.py` uses `event_ids[0]` (JSON insertion order) instead of `min(event_ids)` for EventGroup ID, mutates `proxy/app/config.json` to bake static UDP ports `10319..10335` into generated files, ignores `minor_version`, and lacks a default `case _:` log branch.
  - `json_to_dataclass.py` turns unknown types into `"UnknownType"` (size `0`, corrupting offsets), lacks topological struct sorting, and leaks global `STRUCT_REGISTRY` across runs.
  - `gen_api.py` uses unsorted `set` imports, slices `get` with `[4:]`, requires `Body(...)` on void RPCs, and uses `.replace("Manager", "")`.
  - Hardcoded UDP port ranges in both `srp-app` and `srp-simulations` prevent running `pytest -n auto` in parallel.
- **Target Architecture:** Single CLI-driven codegen pipeline pinned to a locked `system_definition` commit SHA that generates Python wire models, service adapters, FastAPI/Socket.IO contracts, and Flutter typed service definitions deterministically; move sensor scaling into declarative calibration config outside generated files; make `SD_PORT` and client/server UDP port bases runtime-configurable in both `srp-app` and `srp-simulations`.

#### P2.5 — Integrating the Remaining 9 Flight Computer Services into the Operator UI
- **Current State:** All 17 services run in `api/app.py` and Nginx, but `desktop/lib/data/services_config.dart` only renders the 8 Engine/GSE services.
- **Remaining 9 Services to Wire:** `FcRadioService` (545), `RadioService` (530), `EnvAppFc` (529), `FcSysStatService` (523), `FcFileLoggerApp` (531), `GPSService` (519), `MainService` (521), `RecoveryService` (520), `ApogeeDetectService` (555).
- **Guardrail:** `tests/e2e_web/conftest.py:assert_ui_services_parity()` and `desktop/test/unit/services_config_contract_test.dart` automatically enforce UI ↔ backend ↔ E2E parity as each service is added. Follow Section 5 of [`docs/TESTING.md`](./TESTING.md) when onboarding each service.

#### P2.6 — Dependency Pinning, Supply-Chain Hygiene & Frontend Cache-Control
- **Current Progress & Remaining Debt:** Obsolete Python 3.4 backports (`asyncio`, `typing`) have been removed from `requirements.txt`, `someipy` is pinned to `@095d168a0c3561da4648feffe5d3eecf8bcee581` across `requirements.txt`, `requirements-dev.txt`, and `srp-simulations`, and CI pins `nginx:1.27-alpine`. Remaining rewrite items: transitive Python lockfiles, digest-pinned container base images, pinned Flutter SDK versions, and `Cache-Control: no-cache` on `/index.html`, `flutter_bootstrap.js`, and `flutter_service_worker.js`.
- **Target Architecture:** Adopt a locked dependency workflow (`uv.lock` / hashed lockfile) and digest-pinned container tags; add `Cache-Control: no-cache` for Flutter entrypoints so operators never load stale safety UI after deployments.

---

## 4. Wave 4 Polish Resolution Summary (All Critical, High & Medium Items Closed)

All **4 Wave 4 Critical/High blockers**, all **7 Medium polish items**, and **7 of 9 Low hygiene items** have been resolved, elevating all 5 domains to **A- / A** readiness.

### 4.1 Wave 4 Critical & High Blockers — Resolved (4 / 4)

| Severity | Domain | Exact File(s) | Status | Resolution Applied |
|---|---|---|---|---|
| **CRITICAL** | Flutter Tests | `desktop/test/widget_test.dart`<br>`desktop/test/widget/app_shell_and_sidebar_test.dart` | **RESOLVED** | Added full regression tests for 8 service cards, 26-socket initialization and disposal across login/cancel/admin cycles, `MyApp(initialRouteOverride: '/admin')`, and `!Navigator.of(context).canPop()` after login and logout. |
| **HIGH** | Flutter UI (Safety) | `desktop/lib/widgets/event_widget.dart`<br>`desktop/test/widget/event_widget_test.dart` | **RESOLVED** | Wired `EventService.onConnectionStateChanged()` into `EventWidget` to surface offline/stale visual warnings on socket disconnect, with dedicated disconnect/reconnect widget tests. |
| **HIGH** | Flutter Tests | `desktop/test/widget/app_shell_and_sidebar_test.dart` | **RESOLVED** | Added widget tests covering `_isTogglingSave` double-tap lock, `/save/stop` & `/save/start` HTTP 500/network/`Already collecting data` SnackBars, spectator zero-`/save/status` guarantee, and `Sidebar` `/save/data` error & `_isLoadingCsv` lock paths. |
| **HIGH** | Flutter Tests | `desktop/test/widget/admin_login_page_test.dart` | **RESOLVED** | Replaced pre-latched test state with live `MockClient` tests covering `/config.json` loading, transient 500 fallback + retry recovery, Enter-key submit, visibility toggle, AppBar back arrow, and already-authenticated auto-redirect. |

### 4.2 Wave 4 Medium-Priority Polish Items — Resolved (7 / 7)

| # | Domain | Exact File(s) | Status | Resolution Applied |
|---|---|---|---|---|
| 1 | Documentation | `docs/TESTING.md` | **RESOLVED** | Regenerated Section 4 XFAIL tracker directly from `pytest --collect-only` covering all **125 collected strict `XFAIL` items** across **28 unique test functions in 7 files** with exact node IDs. |
| 2 | CI Artifacts | `.github/workflows/ci.yml` | **RESOLVED** | Passed `--basetemp=test-results/integration-tmp` in `python-someip-integration` and uploaded `srp-app/test-results/` on failure so backend (`backend.log`, `app_*.log`) and simulator logs are always preserved. |
| 3 | Dependencies / CI | `requirements.txt`, `requirements-dev.txt`, `.github/workflows/ci.yml` | **RESOLVED** | Removed obsolete `asyncio`/`typing` backports from `requirements.txt`, pinned `someipy` to `@095d168a0c3561da4648feffe5d3eecf8bcee581` in both requirements files, simplified CI pip install, and pinned `nginx:1.27-alpine` in `nginx-validate`. |
| 4 | Test Harness | `tests/harness/backend.py` | **RESOLVED** | Added `SrpBackendProcess.read_app_logs() -> str` (with post-stop caching in `stop()`) to read `SRP_LOGS_DIR/app_*.log` loguru output directly alongside uvicorn's `backend.log`. |
| 5 | CSV Integration Tests | `tests/integration/test_csv_durability.py` | **RESOLVED** | Tightened timestamp monotonicity to strict `assert later > earlier` in both the main cadence test and SIGTERM shutdown test, and tightened cadence lower bound from `0.05` to `0.07` (catching 20 Hz dual-writer bugs). |
| 6 | CSV Integration Tests | `tests/integration/test_csv_durability.py` | **RESOLVED** | Added post-SIGTERM assertions verifying `"Application shutdown complete"` in `backend.read_logs()`, `"Stopped collecting data"` in `backend.read_app_logs()`, and zero `"Traceback"` in both logs. |
| 7 | Flutter Test Hygiene | `desktop/test/widget_test.dart`, `app_shell_and_sidebar_test.dart`, `admin_login_page_test.dart` | **RESOLVED** | Wired `resetAllAppTestState()` in `setUp` and `tearDown` across all widget test files to eliminate cross-test static DI hook leakage. |

### 4.3 Wave 4 Low-Priority Hygiene Items — Status

**Resolved (7 / 9):**
- Fixed `Path(bundled_exe).parents[2]` off-by-one for Playwright `--only-shell` headless fallback (`tests/e2e_web/conftest.py`).
- Wired `browser_context.tracing.start(screenshots=True, snapshots=True)` and automatic `trace.zip` export into `test-results/e2e_web/<test_name>/trace.zip` on failure (`tests/e2e_web/conftest.py`, aligned with `.github/workflows/ci.yml`).
- Added `test-results/` to `.gitignore`.
- Replaced fixed `asyncio.sleep(0.25)` in `/save/reset` auth xfail setup with deadline-bounded `GET /save/status` polling (`tests/integration/test_safety_and_failure_modes.py`).
- Unblocked `_poll_once` immediately on `event_error` and guarded `backend.stop()` / `sim.stop()` independently in `disconnected_ecu_backend` (`tests/integration/test_safety_and_failure_modes.py`).
- Added `.NOTPARALLEL:` guard in `Makefile` so explicit `make -j test-integration test-e2e-web` cannot collide on `SD_PORT=30490`.
- Cleared `AdminConfig._pendingLoad` inside `finally` (`desktop/lib/config/admin_config.dart`).

**Optional Non-Blocking Backlog (2 Low Items):**
1. **Wire/Parser unit edge cases** (`tests/unit/test_someip_serialization.py`, `tests/unit/test_scaling_and_parsers.py`): Optionally add strict `xfail` unit tests for `Uint8`/`Sint16` float truncation (`from_json(3.9)`) and bool-as-int coercion (`from_json(True)`), plus an out-of-order `event_ids` parser test pinning `min(event_ids)`.
2. **`SrpWebProxyServer` dedicated unit tests** (`tests/harness/web_proxy.py`): Optionally add fast async unit tests in `tests/unit/` mirroring the live-verified WS close-code forwarding, subprotocol negotiation, `HEAD` `Content-Length`, multi-value headers, `/socket.io/` trailing-slash parity, and `502` on upstream `ClientError`.
