"""Nginx template routing, headers/timeouts, docker-entrypoint.sh escaping, and nginx -t tests.

IMPORTANT: Never imports ``api.app`` at module level, so pytest collection never creates
files in ``logs/`` or hijacks pytest's root logging handlers. FastAPI route and Socket.IO
namespace inspection runs in an isolated subprocess with ``SRP_CSV_DATA_DIR`` and
``SRP_LOGS_DIR`` pointed at ``tmp_path``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import NoReturn

import pytest

from tests import manifest_helpers

pytestmark = [pytest.mark.integration, pytest.mark.nginx]

REPO_ROOT = Path(__file__).resolve().parents[2]
NGINX_TEMPLATE_PATH = REPO_ROOT / "desktop" / "nginx" / "nginx.conf.template"
ENTRYPOINT_PATH = REPO_ROOT / "desktop" / "docker-entrypoint.sh"
REPO_LOGS_DIR = REPO_ROOT / "logs"
SOCKETIO_LIFECYCLE_EVENTS = frozenset({"connect", "disconnect"})

def _skip_or_fail_in_ci(reason: str) -> NoReturn:
    """In CI (CI=true), fail explicitly instead of silently skipping validation."""
    if os.environ.get("CI") == "true":
        pytest.fail(f"{reason} (CI=true forbids skipping nginx/docker validation)")
    pytest.skip(reason)


def _inspect_api_app_routes_isolated(tmp_path: Path) -> tuple[list[str], dict[str, set[str]]]:
    """Inspect api.app OpenAPI paths and the Socket.IO event handlers of each namespace in an isolated subprocess."""
    csv_dir = tmp_path / "isolated_csv"
    logs_dir = tmp_path / "isolated_logs"
    env = os.environ.copy()
    env["SRP_CSV_DATA_DIR"] = str(csv_dir)
    env["SRP_LOGS_DIR"] = str(logs_dir)

    script = (
        "import json; "
        "import api.app as backend_app; "
        "paths = sorted(backend_app.app.openapi()['paths'].keys()); "
        "handlers = {ns: sorted(events) for ns, events in backend_app.sio.handlers.items() if ns and ns != '/'}; "
        "print(json.dumps({'openapi_paths': paths, 'sio_handlers': handlers}))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, (
        f"Failed to inspect api.app in isolated subprocess (rc={proc.returncode}):\n"
        f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    handlers = {namespace: set(events) - SOCKETIO_LIFECYCLE_EVENTS for namespace, events in payload["sio_handlers"].items()}
    return payload["openapi_paths"], handlers


def _extract_location_block(template: str, location_prefix: str) -> str:
    """Extract the body of an nginx ``location`` block starting with ``location_prefix``."""
    idx = template.find(location_prefix)
    assert idx != -1, f"Missing nginx block {location_prefix!r} in {NGINX_TEMPLATE_PATH}"
    open_brace = template.find("{", idx)
    assert open_brace != -1, f"Malformed nginx block {location_prefix!r}: missing '{{'"
    depth = 0
    for pos in range(open_brace, len(template)):
        ch = template[pos]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return template[open_brace + 1 : pos]
    raise AssertionError(f"Unclosed nginx block starting at {location_prefix!r}")


def _parse_nginx_timeout_seconds(value: str) -> float:
    """Parse an nginx duration literal (e.g., '60s', '86400', '2m') into seconds."""
    m = re.fullmatch(r"(\d+)\s*([smhd]?)", value.strip())
    assert m is not None, f"Unrecognized nginx timeout literal: {value!r}"
    amount = int(m.group(1))
    unit = m.group(2) or "s"
    multipliers = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    return float(amount * multipliers[unit])


def _run_isolated_entrypoint(
    tmp_path: Path,
    *,
    admin_password: str | None = None,
    proxy_upstream: str | None = None,
) -> tuple[Path, Path, subprocess.CompletedProcess[str]]:
    """Run desktop/docker-entrypoint.sh against isolated temp directories (no container paths)."""
    html_dir = tmp_path / "usr" / "share" / "nginx" / "html"
    templates_dir = tmp_path / "etc" / "nginx" / "templates"
    conf_d_dir = tmp_path / "etc" / "nginx" / "conf.d"
    html_dir.mkdir(parents=True, exist_ok=True)
    templates_dir.mkdir(parents=True, exist_ok=True)
    conf_d_dir.mkdir(parents=True, exist_ok=True)

    template_copy = templates_dir / "default.conf.template"
    template_copy.write_text(NGINX_TEMPLATE_PATH.read_text(encoding="utf-8"), encoding="utf-8")

    config_json_path = html_dir / "config.json"
    rendered_conf_path = conf_d_dir / "default.conf"

    script_src = ENTRYPOINT_PATH.read_text(encoding="utf-8")
    # Redirect only the 3 container paths while keeping the script's exact awk/envsubst logic intact
    script_patched = (
        script_src.replace("/usr/share/nginx/html/config.json", str(config_json_path))
        .replace("/etc/nginx/templates/default.conf.template", str(template_copy))
        .replace("/etc/nginx/conf.d/default.conf", str(rendered_conf_path))
    )
    script_path = tmp_path / "docker-entrypoint.sh"
    script_path.write_text(script_patched, encoding="utf-8")
    script_path.chmod(0o755)

    env = os.environ.copy()
    env.pop("ADMIN_PASSWORD", None)
    env.pop("PROXY_UPSTREAM", None)
    if admin_password is not None:
        env["ADMIN_PASSWORD"] = admin_password
    if proxy_upstream is not None:
        env["PROXY_UPSTREAM"] = proxy_upstream

    proc = subprocess.run(
        ["/bin/sh", str(script_path), "true"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    return config_json_path, rendered_conf_path, proc


def test_should_serve_exactly_the_manifest_routes_and_event_handlers_when_the_app_is_imported(
    tmp_path: Path,
) -> None:
    # given
    repo_logs_before = {p.name for p in REPO_LOGS_DIR.iterdir()} if REPO_LOGS_DIR.is_dir() else set()
    expected = (
        {f"/{service.slug}/{method.slug}" for service in manifest_helpers.services() for method in service.methods},
        {f"/{service.slug}": {event.slug for event in service.events} for service in manifest_helpers.services()},
        repo_logs_before,
    )

    # when
    openapi_paths, sio_handlers = _inspect_api_app_routes_isolated(tmp_path)
    repo_logs_after = {p.name for p in REPO_LOGS_DIR.iterdir()} if REPO_LOGS_DIR.is_dir() else set()

    # then
    assert ({path for path in openapi_paths if not path.startswith("/save")}, sio_handlers, repo_logs_after) == expected


def test_nginx_template_socketio_and_static_first_fallback_to_backend() -> None:
    """Page loads get a static file or the app, other methods and /save/ go to @backend, and /socket.io/ is a WebSocket proxy."""
    template = NGINX_TEMPLATE_PATH.read_text(encoding="utf-8")

    root_block = _extract_location_block(template, "location / {")
    assert "error_page 418 = @backend;" in root_block
    assert "if ($request_method !~ ^(GET|HEAD)$)" in root_block
    assert "try_files $uri $uri/ /index.html;" in root_block

    save_block = _extract_location_block(template, "location /save/")
    assert save_block.split() == ["error_page", "418", "=", "@backend;", "return", "418;"]

    backend_block = _extract_location_block(template, "location @backend")
    assert "proxy_pass http://proxy_backend;" in backend_block
    # The backend compares Origin with Host, so Host must keep the port the browser used.
    assert "proxy_set_header Host $http_host;" in backend_block

    # No service is named in nginx: routing must not depend on the system definition.
    for service in manifest_helpers.services():
        assert service.slug not in template, f"nginx template names service {service.slug!r}"

    socketio_block = _extract_location_block(template, "location /socket.io/")
    assert "proxy_pass http://proxy_backend;" in socketio_block
    assert "proxy_http_version 1.1;" in socketio_block
    assert "proxy_set_header Upgrade $http_upgrade;" in socketio_block
    assert "proxy_set_header Connection $connection_upgrade;" in socketio_block
    assert "proxy_set_header Host $host;" in socketio_block
    assert "proxy_set_header X-Real-IP $remote_addr;" in socketio_block
    assert "proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;" in socketio_block
    assert "proxy_set_header X-Forwarded-Proto $scheme;" in socketio_block


def test_nginx_template_config_json_no_store_and_reasonable_rest_timeout() -> None:
    """Verify Cache-Control: no-store on /config.json, security headers, and bounded REST timeout."""
    template = NGINX_TEMPLATE_PATH.read_text(encoding="utf-8")

    # 1. /config.json must explicitly prevent caching (no-store)
    config_block = _extract_location_block(template, "location = /config.json")
    cc_match = re.search(
        r'add_header\s+Cache-Control\s+"([^"]+)"\s+always;',
        config_block,
    )
    assert cc_match is not None, (
        f"Missing 'add_header Cache-Control ... always;' inside location = /config.json:\n{config_block}"
    )
    assert "no-store" in cc_match.group(1).lower(), (
        f"Expected Cache-Control to include 'no-store' on /config.json, got {cc_match.group(1)!r}"
    )

    # Security headers present on server and /config.json
    assert 'add_header X-Content-Type-Options "nosniff" always;' in template
    assert "add_header X-Frame-Options" in template

    # 2. REST API location block must have a reasonable bounded proxy_read_timeout (<= 120s, NOT 86400s)
    rest_block = _extract_location_block(template, "location @backend")
    rest_timeout_match = re.search(r"proxy_read_timeout\s+([^;]+);", rest_block)
    assert rest_timeout_match is not None, (
        f"Missing explicit proxy_read_timeout in REST API location block:\n{rest_block}"
    )
    rest_timeout_s = _parse_nginx_timeout_seconds(rest_timeout_match.group(1))
    assert 5.0 <= rest_timeout_s <= 120.0, (
        f"Expected bounded REST proxy_read_timeout in [5s, 120s], got {rest_timeout_s}s "
        f"(raw: {rest_timeout_match.group(1)!r})"
    )

    # 3. /socket.io/ WebSocket block retains a long proxy_read_timeout (>= 3600s)
    socketio_block = _extract_location_block(template, "location /socket.io/")
    ws_timeout_match = re.search(r"proxy_read_timeout\s+([^;]+);", socketio_block)
    assert ws_timeout_match is not None, "Missing proxy_read_timeout in /socket.io/ block"
    ws_timeout_s = _parse_nginx_timeout_seconds(ws_timeout_match.group(1))
    assert ws_timeout_s >= 3600.0, (
        f"Expected long WebSocket proxy_read_timeout (>= 3600s) on /socket.io/, got {ws_timeout_s}s"
    )


def test_docker_entrypoint_default_values(tmp_path: Path) -> None:
    """Running docker-entrypoint.sh with default env writes default password and upstream."""
    if shutil.which("envsubst") is None:
        _skip_or_fail_in_ci("envsubst binary not installed on host")

    config_json_path, rendered_conf_path, proc = _run_isolated_entrypoint(tmp_path)
    assert proc.returncode == 0, f"Entrypoint failed: {proc.stderr}"

    parsed_cfg = json.loads(config_json_path.read_text(encoding="utf-8"))
    assert parsed_cfg == {"adminPassword": "srp-admin"}

    rendered_conf = rendered_conf_path.read_text(encoding="utf-8")
    assert "server host.docker.internal:5000;" in rendered_conf
    assert "${PROXY_UPSTREAM}" not in rendered_conf


@pytest.mark.parametrize(
    "password",
    [
        "simple-password-123",
        'p@ss "with quotes" and spaces',
        r"back\slash\path",
        r'combo "quote" and \backslash\ and   spaces!',
        "tab\tseparated\tpass",
        "carriage\rreturn",
        "newline\nin\npassword",
        "crlf\r\nwindows\r\nenv",
        "dollar$HOME&amp&percent%slash/quote'",
        'all\tctrl\r\n"quote"\\slash $USER & spaces',
    ],
    ids=[
        "normal",
        "quotes-and-spaces",
        "backslashes",
        "quotes-backslashes-spaces",
        "tabs",
        "carriage-return",
        "newlines",
        "crlf",
        "dollar-and-ampersand",
        "combined-control-and-special-chars",
    ],
)
def test_docker_entrypoint_password_json_escaping_and_envsubst(
    tmp_path: Path, password: str
) -> None:
    """docker-entrypoint.sh safely JSON-escapes control chars, quotes, backslashes, spaces, $, &."""
    if shutil.which("envsubst") is None:
        _skip_or_fail_in_ci("envsubst binary not installed on host")

    upstream = "127.0.0.1:5055"
    config_json_path, rendered_conf_path, proc = _run_isolated_entrypoint(
        tmp_path,
        admin_password=password,
        proxy_upstream=upstream,
    )
    assert proc.returncode == 0, f"Entrypoint failed: {proc.stderr}"

    raw_json = config_json_path.read_text(encoding="utf-8")
    # RFC 8259 forbids raw unescaped ASCII control chars (< 0x20) inside JSON strings
    for ch in raw_json.rstrip("\n"):
        assert ord(ch) >= 0x20, (
            f"Raw unescaped control char 0x{ord(ch):02x} leaked into config.json: {raw_json!r}"
        )
    parsed_cfg = json.loads(raw_json)
    assert parsed_cfg == {"adminPassword": password}

    rendered_conf = rendered_conf_path.read_text(encoding="utf-8")
    assert f"server {upstream};" in rendered_conf
    assert "${PROXY_UPSTREAM}" not in rendered_conf
    # Verify envsubst '${PROXY_UPSTREAM}' preserved all nginx runtime variables
    for nginx_var in (
        "$http_upgrade",
        "$connection_upgrade",
        "$host",
        "$remote_addr",
        "$proxy_add_x_forwarded_for",
        "$scheme",
        "$uri",
    ):
        assert nginx_var in rendered_conf, (
            f"envsubst unexpectedly stripped nginx variable {nginx_var!r}"
        )


@pytest.mark.parametrize(
    "bad_upstream",
    [
        "127.0.0.1:5000; malicious",
        "127.0.0.1:5000 { }",
        "127.0.0.1 5000",
    ],
    ids=["semicolon-injection", "braces-injection", "whitespace-injection"],
)
def test_docker_entrypoint_rejects_invalid_proxy_upstream(
    tmp_path: Path, bad_upstream: str
) -> None:
    """docker-entrypoint.sh fails closed on PROXY_UPSTREAM containing whitespace, ';', or '{}'."""
    _cfg, _conf, proc = _run_isolated_entrypoint(tmp_path, proxy_upstream=bad_upstream)
    assert proc.returncode != 0, (
        f"Expected entrypoint to reject invalid PROXY_UPSTREAM={bad_upstream!r}"
    )


def test_nginx_rendered_config_syntax_with_docker_nginx_t(tmp_path: Path) -> None:
    """Validate rendered nginx config via nginx:alpine nginx -t (fails in CI if Docker/envsubst missing)."""
    if shutil.which("docker") is None:
        _skip_or_fail_in_ci("docker CLI not installed on host")
    if shutil.which("envsubst") is None:
        _skip_or_fail_in_ci("envsubst binary not installed on host")

    # Check docker daemon connectivity quickly
    info_proc = subprocess.run(
        ["docker", "info"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if info_proc.returncode != 0:
        _skip_or_fail_in_ci(f"docker daemon not accessible: {info_proc.stderr.strip()}")

    # Use a resolvable loopback upstream so `nginx -t` does not fail on host.docker.internal DNS
    _cfg, rendered_conf_path, ep_proc = _run_isolated_entrypoint(
        tmp_path,
        admin_password="test\tpassword\r\n\"\\$&",
        proxy_upstream="127.0.0.1:5000",
    )
    assert ep_proc.returncode == 0, f"Entrypoint failed: {ep_proc.stderr}"

    rendered_conf = rendered_conf_path.read_text(encoding="utf-8")

    try:
        nginx_proc = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "-i",
                "--entrypoint",
                "/bin/sh",
                "nginx:alpine",
                "-c",
                "cat > /etc/nginx/conf.d/default.conf && nginx -t",
            ],
            input=rendered_conf,
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
    except subprocess.TimeoutExpired:
        _skip_or_fail_in_ci("Timed out pulling/running nginx:alpine in docker")

    combined = f"{nginx_proc.stdout}\n{nginx_proc.stderr}"
    if nginx_proc.returncode != 0 and any(
        err in combined.lower()
        for err in (
            "unable to find image",
            "could not resolve host",
            "no such host",
            "temporary failure in name resolution",
            "dial tcp",
            "pull access denied",
            "permission denied",
        )
    ):
        _skip_or_fail_in_ci(f"docker could not pull/run nginx:alpine: {combined.strip()}")

    assert nginx_proc.returncode == 0, f"nginx -t failed:\n{combined}"
    assert "syntax is ok" in combined.lower()
    assert "test is successful" in combined.lower()
