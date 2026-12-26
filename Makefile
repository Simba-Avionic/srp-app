PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)

# Prevent explicit parallel test invocations (e.g. `make -j test-integration test-e2e-web`)
# from colliding on fixed SOME/IP UDP ports (SD_PORT=30490, client ports 10319-10335),
# while preserving `$(MAKE) -j 2 run-proxy ...` inside `run-all` / `run-all-desktop`.
ifeq ($(filter run-proxy run-web run-desktop,$(MAKECMDGOALS)),)
.NOTPARALLEL:
endif

.PHONY: clean update-deps run-all run-all-desktop run-proxy run-desktop run-web \
	generate generate-check lint type-check check \
	test-unit test-integration test-flutter build-web-e2e test-e2e-web test-all

# Code that the type checker covers; the linters also cover the unit tests. Legacy tests are left out on purpose.
CHECKED_PACKAGES = codegen api proxy
LINTED_PATHS = $(CHECKED_PACKAGES) tests/unit tests/manifest_helpers.py

clean:
	rm -rf desktop/build/*

update-deps:
	echo "Updating python packages..."
	$(PYTHON) -m pip install -r requirements.txt
	echo "Updating flutter packages and building web app.."
	cd desktop && flutter pub upgrade && flutter build web --release --no-web-resources-cdn

# Opcja 1: Odpala Backend + Web przez Nginx (Dla wielu osób przez przeglądarkę)
run-all:
	mkdir -p desktop/data/csv
	chmod u+rwx desktop/data/csv
	$(MAKE) -j 2 run-proxy run-web

# Opcja 2: Odpala Backend + Lokalną wersję okienkową Linux na RPi
run-all-desktop:
	mkdir -p desktop/data/csv
	chmod u+rwx desktop/data/csv
	$(MAKE) -j 2 run-proxy run-desktop

run-proxy:
	$(PYTHON) -m api.app

# Serwowanie aplikacji przez Nginx
run-web:
	echo "Deploying Flutter Web to Nginx..."
	rm -rf /var/www/html/*
	cp -r desktop/build/web/* /var/www/html/
	echo "Ensuring Nginx service is running..."
	sudo systemctl start nginx
	echo "Application is live at http://localhost (or your RPi IP)"

# Uruchomienie natywnej aplikacji Linux (Desktop)
run-desktop:
	chmod +x desktop/build/linux/x64/release/bundle/desktop
	./desktop/build/linux/x64/release/bundle/desktop

# --- Code generation (see docs/codegen.md) ---

generate:
	$(PYTHON) -m codegen

generate-check:
	$(PYTHON) -m codegen --check

# --- Test & verification targets ---

lint:
	$(PYTHON) -m ruff check $(LINTED_PATHS)
	$(PYTHON) -m ruff format --check $(LINTED_PATHS)

type-check:
	$(PYTHON) -m mypy $(CHECKED_PACKAGES)

check: generate-check lint type-check test-unit

test-unit:
	$(PYTHON) -m pytest tests/unit

test-integration:
	$(PYTHON) -m pytest tests/integration

test-flutter:
	cd desktop && ([ -f .dart_tool/package_config.json ] || flutter pub get) && flutter analyze --no-pub && flutter test

build-web-e2e:
	cd desktop && flutter build web --release --dart-define=BASE_URL= --no-wasm-dry-run --no-web-resources-cdn

test-e2e-web:
	$(PYTHON) -m pytest tests/e2e_web --timeout=180

test-all:
	$(MAKE) test-unit
	$(MAKE) test-flutter
	$(MAKE) test-integration
	$(MAKE) build-web-e2e
	$(MAKE) test-e2e-web
