import json
import os

script_dir = os.path.dirname(os.path.abspath(__file__))
config_path = os.path.join(script_dir, "config.json")

_defaults: dict = {}
if os.path.exists(config_path):
    with open(config_path) as file:
        _defaults = json.load(file)


def _get(key: str, cast=str):
    env_value = os.environ.get(key)
    if env_value:
        return cast(env_value)
    if key in _defaults:
        return _defaults[key]
    raise KeyError(f"Missing config value: {key}")


MULTICAST_GROUP = _get("MULTICAST_GROUP")
INTERFACE_IP = _get("INTERFACE_IP")
SD_PORT = _get("SD_PORT", int)
# Browser pages on other origins that may send commands; the UI behind nginx opened by IP address is same-origin and needs no entry.
CORS_ALLOWED_ORIGINS: list[str] = _get(
    "CORS_ALLOWED_ORIGINS", lambda value: [origin.strip() for origin in value.split(",") if origin.strip()]
)
