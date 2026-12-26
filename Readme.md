# srp-app

Ground-station app for the computers of SimLE's Orzeł 7 rocket. It shows live readings from the ECUs, sends them commands (engine, valves, recovery, refuelling and so on) and records telemetry to CSV. It talks to the ECUs over SOME/IP, using a fork of [someipy](https://chrizog.github.io/someipy/).

**The app is generated from the system definition.** There is no code per service: when the definition gets a new service, command or event, the app gets it too.

## How it works

```
ECUs  ──SOME/IP (UDP)──  proxy  ──  server  ──REST + Socket.IO──  user interface
                        proxy/      api/                          desktop/
```

| Part | Folder | What it does |
| --- | --- | --- |
| Proxy | `proxy/` | Finds the ECUs with SOME/IP service discovery, calls their methods, receives their events and keeps the last value of each |
| Server | `api/` | FastAPI app on port 5000, in the same process as the proxy. Commands come in over REST, events go out over Socket.IO, and it records the CSV |
| User interface | `desktop/` | Flutter app, used in a browser or as a Linux desktop app. Anyone can watch; sending commands needs the admin password |

All three read what exists from two generated files, and generic code does the rest:

```
system_definition/   the SOME/IP contract (git submodule)     ─┐                   ┌─ generated/system.json                    proxy, server
                                                               ├─ make generate ───┤
srp_app.json         labels, units, scaling, confirmations    ─┘                   └─ desktop/lib/generated/system.g.dart      user interface
```

Never edit the generated files by hand. The Dart one is compiled into the user interface, so rebuild that after a change.

## Get the code

```bash
git clone --recurse-submodules https://github.com/Simba-Avionic/srp-app.git
```

In an existing clone, run `git submodule sync && git submodule update --init`.

## Run with Docker

```bash
cp .env.example .env      # first time only, then edit it
docker compose up --build -d
```

To use the published images instead of building them, run `docker compose pull && docker compose up -d`.

The user interface is at `http://<host IP>:8080` and the API at `http://<host IP>:5000`. The browser needs no internet access.

| Setting in `.env` | Meaning |
| --- | --- |
| `INTERFACE_IP` | **The important one:** the IP address of this machine (for example the Raspberry Pi) in the ECUs' network |
| `MULTICAST_GROUP` | SOME/IP service discovery multicast address; must match the ECUs |
| `SD_PORT` | SOME/IP service discovery port |
| `DESKTOP_PORT` | Port of the user interface |
| `ADMIN_PASSWORD` | Password for admin mode; read when the container starts, so changing it needs no rebuild |
| `CORS_ALLOWED_ORIGINS` | Only needed when the user interface is opened by host name instead of IP address, for example `http://rpi.local:8080` |
| `LOG_LEVEL` | Log level of the proxy and server |
| `CSV_DATA_DIR`, `LOGS_DIR` | Folders on the host for recordings and logs |

The proxy container uses `network_mode: host`, because SOME/IP needs UDP multicast on the physical network interface.

## Run without Docker

You need Ubuntu, Python 3.12 and, to build the user interface, Flutter (the version CI uses is `FLUTTER_VERSION` in `.github/workflows/ci.yml`).

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
sudo ip addr add 224.224.224.245 dev lo autojoin   # needed by someipy, again after each reboot
```

Set `INTERFACE_IP` in `proxy/app/config.json` to this machine's address in the ECUs' network. The same file holds `MULTICAST_GROUP`, `SD_PORT` and `CORS_ALLOWED_ORIGINS`; environment variables with those names override it. Then start one of these:

| Command | Starts | Build first, in `desktop/` |
| --- | --- | --- |
| `make run-proxy` | Proxy and server only | |
| `make run-all` | Proxy, server and the web interface in the system's nginx, at `http://localhost`. **It replaces everything in `/var/www/html`** | `flutter build web --release --no-web-resources-cdn` |
| `make run-all-desktop` | Proxy, server and the Linux desktop app | `flutter build linux --release` |

These builds look for the server at `http://localhost:5000`. For another address, add `--dart-define=BASE_URL=http://<address>:5000` to the build command.

The proxy opens one UDP port per service on `INTERFACE_IP`, starting at 10319.

### Who may send commands

The server refuses (403) a command from a web page whose origin it doesn't know. A page passes if it was opened at the server's own IP address (or `localhost`) and port, or if its origin is listed in `CORS_ALLOWED_ORIGINS`. A host name always has to be listed. Requests without an `Origin` header, such as from curl or the desktop app, aren't checked.

The admin password only protects the user interface. **The server itself doesn't ask for a login, so anyone who can reach it can send commands. Keep it on an isolated network.** The known gaps are listed in [docs/TESTING.md](docs/TESTING.md#4-known-gaps-xfail-tracker).

## Change a service, command or event

1. Change the definition in the [system_definition](https://github.com/Simba-Avionic/system_definition) repository, then move the submodule to it: `git -C system_definition pull origin master`.
2. If needed, edit `srp_app.json`. It holds what the definition can't say: button labels and their values, confirmations, units, scaling and smoothing. Without an entry, a command gets a plain SEND button, text box or form.
3. Run `make generate`, then `make check`.
4. Commit the submodule, `srp_app.json` and the generated files together.

For example, this gives a command two labelled buttons and makes another ask before sending:

```json
"FuelService": {
  "methods": {
    "Abort": {
      "control": "buttons",
      "options": [
        {"label": "ABORT OXIDIZER", "value": 0},
        {"label": "ABORT PFS", "value": 1}
      ]
    },
    "StartRefueling": {"control": "form", "confirm": true}
  }
}
```

**The values in `srp_app.json` are copied by hand.** Nothing notices if an ECU later gives a number a different meaning, so check them against the ECU's code.

### What GitHub does for you

- **A pull request in system_definition is tested against the whole app**, using that repository's `verify-srp-app.yaml` workflow (it starts working once that file is on system_definition's master). The app is generated from the changed definition and goes through all of this repository's CI.
- **A pull request here that moves `system_definition` or changes `srp_app.json`** gets the regenerated files committed to it, unless it comes from a fork.
- **To get the app for a definition without doing it by hand**, run Actions → Regenerate from system_definition. It pushes a branch and gives a link to open the pull request.
- **An srp-app pull request can also be opened for every system_definition pull request.** That needs an access token, stored as the secret `SRP_APP_TOKEN` in system_definition.

Nothing is merged automatically, and no check is required before merging, so look at the CI result and at the diff of `generated/system.json` yourself. All the rules and the token setup are in [docs/codegen.md](docs/codegen.md).

## Recordings

A recording is written to `data.csv` as it runs, in `desktop/data/csv/` (or `$SRP_CSV_DATA_DIR`; with Docker, `CSV_DATA_DIR` from `.env`). A new recording is added to the end of the file. If the columns have changed because the system changed, the old file is set aside and a new one is started.

## Test

```bash
.venv/bin/pip install -r requirements-dev.txt
make check       # generated files, lint, types and unit tests
make test-all    # unit, Flutter, SOME/IP integration and browser tests
```

The integration and browser tests need some one-time setup, described in [docs/TESTING.md](docs/TESTING.md).

## Release

Pushing a tag such as `v1.2.3` runs the full CI and, only if it passes, publishes the Docker images.

## More documentation

- [docs/codegen.md](docs/codegen.md): the generator, `srp_app.json`, the REST and Socket.IO interfaces, the CSV format and CI
- [docs/TESTING.md](docs/TESTING.md): the test suites, their setup and the known gaps
