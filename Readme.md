**Introduction**  
Application based on SimBa software fork of this library [https://chrizog.github.io/someipy/](https://chrizog.github.io/someipy/) .   
Allowing you to communicate with your ECUs via SOME/IP protocol. The application is designed to steer the engine and communicate with the computers of SimLE’s Orzeł 7 rocket. It is going to be used in the rocket’s static tests.

**Requirements:**

- Ubuntu  
- Python 3.12  
- Android Studio Dart and Flutter to make changes to the interface  
- Adjusting local network as said in someipy library, remember to do accordingly with the desired state

*sudo ip addr add 224.224.224.245 dev lo autojoin*

- If you want to run two application on the local machine: add another addresses to localhost interface  
  sudo ip addr add 127.0.0.2/24 dev lo




**General Information**  
Application is based on 3 layers each one is responsible for a different part of the communication allowing for robust data transmission.

### **1\. Proxy (Communicates with ECUs via SOME/IP):**

* **Role**: The Proxy interacts with the ECUs (Electronic Control Units) using the SOME/IP protocol. It sends requests and receives responses from ECUs over a network.  
    
* **Technology**: It communicates using **SOME/IP** (Scalable service-Oriented Middleware over IP) which is designed for automotive systems to allow distributed communication.  
    
* **Responsibilities**:  
  * Handles the SOME/IP protocol specifics.  
  * Interfaces with ECUs, making requests and handling responses.

  ### **2\. Server (Bridge between Proxy and User Interface):**

* **Role**: The Server acts as an intermediary between the Proxy and the User Interface (UI), providing an abstraction layer for easier communication. It ensures that the UI can interact with the Proxy without needing to understand the details of the underlying SOME/IP protocol.  
    
* **Technology**: The Server exposes a set of REST APIs for communication and utilizes **Socket.IO** for event-driven communication.  
    
  * **REST API**: The Server exposes **RESTful APIs** to handle synchronous communication with the UI. These are used for calling SOME/IP methods  
      
  * **Socket.IO**: The Server uses **Socket.IO** for asynchronous event-driven communication. This is used for handling SOME/IP events.  
      
* **Responsibilities**:  
  * Manages requests from the UI and forwards them to the Proxy using SOME/IP for method calls (via REST).  
  * Manages events from the Proxy (via SOME/IP) and communicates them to the UI using Socket.IO.

### **3\. User Interface (UI):**

Created with Flutter and Dart.

* The UI communicates with the Server using REST APIs for method calls and Socket.IO for real-time event communication.  
* It receives responses or events from the Server and presents them to the user.

### Change the system

The application is generated from two inputs: `system_definition/` (the SOME/IP contract, a git submodule) and `srp_app.json` (what the contract cannot say). Nothing per service is written by hand. See [docs/codegen.md](docs/codegen.md) for the full design.

Clone with the submodule:

```bash
git clone --recurse-submodules https://github.com/Simba-Avionic/srp-app.git
# or, in an existing clone:
git submodule sync && git submodule update --init
```

To add or change a service, method or event:

1. Edit the definition in `system_definition` (or bump the submodule to a newer commit: `git -C system_definition pull origin master`), and edit `srp_app.json` if the app needs extra information.
2. Run `make generate`. It rewrites `generated/system.json` and `desktop/lib/generated/system.g.dart`.
3. Run `make check` (generated files, lint, types, unit tests), then commit the submodule bump, `srp_app.json` and the generated files together.

CI runs `make generate-check` and fails if the committed output does not match the inputs. A definition change is checked and brought into srp-app like this:

- **Every system_definition PR is checked against the whole app, with no credential.** system_definition's `verify-srp-app.yaml` calls this repository's CI (`.github/workflows/ci.yml`) with the PR's merge result (the PR merged into system_definition's master). CI generates the app from that commit and runs every job (unit, integration, Flutter, browser end-to-end), and the result shows as a check on the system_definition PR. If the app does not generate, the check fails with the codegen error in its log. It tests srp-app's `feat/generate-from-system-definition` branch (PR 18) until that merges, and `master` after. The run summary names the srp-app commit and the system_definition commit it tested, because an srp-app change can turn a definition PR red too, and the run keeps the regenerated files as the artifact `srp-app-generated-<sha>`. The check does nothing until a system_definition maintainer merges `verify-srp-app.yaml` there; only a PR that adds it runs it before then.
- **What stays manual without a credential: committing the regenerated app into srp-app and opening the srp-app PR.** In srp-app, Actions → Regenerate from system_definition → Run workflow, with `definition_ref` set to the system_definition commit (the check's run summary gives it), `master`, or for example `pull/31/head` to try a PR before it merges. It branches from the default branch, pushes `bot/system-definition-<sha>`, starts CI on it and links in its run summary to open the PR. The same summary also lists the `git` and `make generate` commands to do it by hand.
- **An srp-app PR that bumps `system_definition` or changes `srp_app.json` gets the regenerated app committed into it.** The regenerate workflow runs `make generate`, commits the result to the PR branch and starts CI on it. If you did not run `make generate` yourself, the first CI run on your commit fails with stale generated files; the bot's commit supersedes it. PRs from forks are not regenerated; run `make generate` yourself.
- **Optional: an srp-app PR for every system_definition PR.** That needs one credential, a fine-grained token of a machine account with the Write role on srp-app (or a GitHub App), with Contents and Pull requests read and write on srp-app, stored as the secret `SRP_APP_TOKEN` in system_definition, because system_definition's own token cannot push to or open PRs here. system_definition's `deliver-srp-app.yaml` is ready for it and does nothing but print a notice until the secret exists. Setup and expiry are in `docs/codegen.md` (CI).

When you review, read the diff of `generated/system.json`, which is the interface change. The CI run that the regenerate workflow starts tests the srp-app branch tip, not the merge result, and no check is required before merging, so look at the CI result yourself before you merge. See `docs/codegen.md` (CI).

---

**Adjusting server**

- Create virtual environment in srp-app directory, activate it and install requirements.txt

### Konfiguracja sieci i proxy

Proxy komunikuje się z ECU wyłącznie przez **UDP** (multicast Service Discovery + unicast metody/eventy). Konfiguracja steruje tym, na jakim interfejsie i adresach nasłuchuje proces Pythona.

#### Uruchomienie lokalne (bez Dockera)

Edytuj `proxy/app/config.json`:

| Parametr | Przykład | Co robi | Dlaczego to ustawić |
|----------|----------|---------|---------------------|
| `MULTICAST_GROUP` | `224.224.224.245` | Adres multicast SOME/IP SD | Musi być zgodny z siecią ECU i biblioteką someipy |
| `INTERFACE_IP` | `192.168.10.49` | IP interfejsu, na którym proxy binduje porty UDP klientów (`client_port_base` z `srp_app.json` plus indeks usługi; dziś 10319–10335 dla 17 usług) | **Najważniejszy parametr** — ustaw IP maszyny (np. RPi) w sieci, w której siedzą ECU |
| `SD_PORT` | `30490` | Port Service Discovery | Standardowy port SOME/IP SD |
| `CORS_ALLOWED_ORIGINS` | `["http://localhost", "http://127.0.0.1"]` | Originy stron w przeglądarce, które mogą wysyłać komendy i żądania `/save/*` (zmienna środowiskowa: lista po przecinku, spacje są pomijane) | Backend odrzuca (403, nic nie wysyła ani nie kasuje) żądanie inne niż GET/HEAD/OPTIONS, którego nagłówek `Origin` nie jest na tej liście, chyba że wskazuje ten sam adres IP (lub `localhost`) i port co nagłówek `Host`. UI z nginx (Docker) otwarte jako `http://<IP-hosta>:8080` działa bez wpisu, bo nginx przekazuje `Host` z portem. Otwarte pod nazwą hosta (np. `http://rpi.local:8080`) wymaga wpisu `http://rpi.local:8080`, bo nazwa hosta nie chroni przed DNS rebinding. Żądania bez `Origin` (curl, aplikacja natywna) nie są sprawdzane. `make run-web`: `http://localhost` → `http://localhost:5000` |

**Przed startem** na hoście (wymagane przez someipy):

```bash
sudo ip addr add 224.224.224.245 dev lo autojoin
```

Dla testów dwóch instancji na jednej maszynie:

```bash
sudo ip addr add 127.0.0.2/24 dev lo
```

#### Uruchomienie przez Docker

Obrazy są wpisane na sztywno w `docker-compose.yml` (`ghcr.io/simba-avionic/srp-app-*:latest`). W `.env` ustaw tylko to, co zależy od maszyny:

```bash
cp .env.example .env
docker compose up --build -d
```

Pobranie gotowych obrazów z GHCR (bez lokalnego buildu):

```bash
docker compose pull && docker compose up -d
```

| Parametr w `.env` | Opis |
|-------------------|------|
| `INTERFACE_IP` | IP RPi w LAN ECU (proxy w `network_mode: host`) |
| `MULTICAST_GROUP` | Adres multicast SOME/IP SD |
| `SD_PORT` | Port Service Discovery |
| `DESKTOP_PORT` | Port nginx z UI |
| `ADMIN_PASSWORD` | Hasło trybu administratora |
| `CORS_ALLOWED_ORIGINS` | Opcjonalnie: originy UI otwieranego pod nazwą hosta, np. `http://rpi.local:8080` (patrz tabela konfiguracji wyżej); puste = wartość z `config.json` |

**Dlaczego proxy ma `network_mode: host`?**  
SOME/IP wymaga UDP multicast na fizycznym interfejsie. Kontener desktop proxuje API do `host.docker.internal:5000`.

- Verify server and desktop app are communicating via the same address (lokalnie: `localhost:5000`; Docker: UI na porcie 8080, API proxowane przez nginx)

**Running application**

#### Lokalnie (Makefile)

```bash
# Backend + web przez nginx systemowy
make run-all

# Backend + natywna aplikacja Linux
make run-all-desktop

# Tylko backend (API na :5000)
make run-proxy
```

#### Docker

```bash
cp .env.example .env   # pierwszy raz
docker compose up --build -d
```

- **UI:** `http://<IP-hosta>:8080`
- **API bezpośrednio:** `http://<IP-hosta>:5000`

Aplikacja web w kontenerze łączy się z API przez nginx (ten sam origin). Przy developmencie poza Dockerem domyślny adres API to `http://localhost:5000` (`desktop/lib/services/base.dart`).


**Additional informations:**  
Saved data is in `desktop/data/csv/data.csv` (or `$SRP_CSV_DATA_DIR/data.csv`). Rows are written while recording, so data appears in the file during a session. If the existing file has a different header (the system changed), it is rotated to a new file instead of being appended to.

How to run the test suites is in [docs/TESTING.md](docs/TESTING.md).

