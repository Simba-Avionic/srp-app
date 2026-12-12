#!/bin/sh
set -e

ADMIN_PASSWORD="${ADMIN_PASSWORD:-srp-admin}"
PROXY_UPSTREAM="${PROXY_UPSTREAM:-host.docker.internal:5000}"

case "$PROXY_UPSTREAM" in
  ""|*[[:space:]\;\{\}]*)
    echo "ERROR: invalid PROXY_UPSTREAM: $PROXY_UPSTREAM" >&2
    exit 1
    ;;
esac

export ADMIN_PASSWORD
awk 'BEGIN {
  for (i = 1; i < 32; i++) {
    ctrl[sprintf("%c", i)] = sprintf("\\u%04x", i)
  }
  ctrl["\b"] = "\\b"
  ctrl["\f"] = "\\f"
  ctrl["\n"] = "\\n"
  ctrl["\r"] = "\\r"
  ctrl["\t"] = "\\t"

  s = ENVIRON["ADMIN_PASSWORD"]
  n = length(s)
  out = ""
  for (i = 1; i <= n; i++) {
    c = substr(s, i, 1)
    if (c == "\\")      out = out "\\\\"
    else if (c == "\"") out = out "\\\""
    else if (c in ctrl) out = out ctrl[c]
    else                out = out c
  }
  printf "{\"adminPassword\":\"%s\"}\n", out
}' > /usr/share/nginx/html/config.json

export PROXY_UPSTREAM
envsubst '${PROXY_UPSTREAM}' \
  < /etc/nginx/templates/default.conf.template \
  > /etc/nginx/conf.d/default.conf

exec "$@"
