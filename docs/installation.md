# Installation

PhoneSimul is a Python package (Python 3.10+) with an optional native dependency, the PJSIP Python bindings (`pjsua2`), which carry real SIP and RTP. Without them, everything still works in demo mode (`--demo`).

## 1. Python package

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install .                      # from a source checkout
```

| Extra | Installs | Use for |
|---|---|---|
| (none) | PyYAML, Click, Pydantic | Headless CLI: servers, containers, CI |
| `gui` | PySide6 | The desktop softphone |
| `keyring` | keyring | Storing account passwords in the OS keyring |
| `speech` | vosk | Offline speech recognition for checking IVR prompts (see [IVR testing](ivr_testing.md#checking-what-the-ivr-says)) |
| `dev` | pytest, pytest-qt, ruff, mypy, pre-commit | Development |
| `all` | gui + keyring | Desktop users |

```bash
pip install ".[gui]"
pip install ".[all]"
pip install -e ".[dev,gui]"        # contributors
```

Running `phonesimul` with no command opens the GUI. Running it with a command (`phonesimul call ...`) uses the CLI. If PySide6 is missing, the GUI prints `pip install 'phonesimul[gui]'` and exits with code 3.

## 2. PJSIP bindings

PJSIP is built from source. The build scripts pin PJSIP **2.15.1** (override it with the `PJSIP_VERSION` environment variable), copy `scripts/config_site.h` into `pjlib/include/pj/config_site.h`, and build the SWIG bindings with `-threads`.

`config_site.h` raises the compile-time limits that a stock build sets for a desk phone:

| Setting | Stock | PhoneSimul build |
|---|---|---|
| `PJSUA_MAX_CALLS` | 32 | 1024 |
| `PJ_IOQUEUE_MAX_HANDLES` | 64 | 4096 (plus `FD_SETSIZE` on Windows) |
| `PJSUA_MAX_ACC` | 8 | 64 |
| `PJSIP_MAX_TSX_COUNT`, `PJSIP_MAX_DIALOG_COUNT` | low | raised |
| `PJ_LOG_MAX_LEVEL` | 5 | 5 |

A stock PJSIP build works for desk-phone use, but fails above about 31 concurrent calls. See [load_testing.md](load_testing.md#scaling).

### Linux

```bash
# Debian/Ubuntu
sudo apt-get install -y build-essential python3-dev python3-venv swig libssl-dev libasound2-dev git
source .venv/bin/activate          # or set PYTHON=/path/to/venv/bin/python
bash scripts/build_pjsip.sh
```

No root access is needed. PJSIP is linked statically into the `pjsua2` module, so the module is self-contained: there is no `make install` and no `LD_LIBRARY_PATH`. The script configures PJSIP with `--enable-epoll`, because the default `select()` I/O queue is limited to 1024 sockets by glibc. On Ubuntu 24.04 with 12 cores, a full build takes about 3 minutes.

`libasound2-dev` (ALSA) is only needed if you want sound-card audio. Servers can skip it and use `media.null_audio: true`.

### macOS

```bash
xcode-select --install
brew install swig openssl@3
bash scripts/build_pjsip.sh
```

### Windows

Requirements:

- Visual Studio 2019 or later, or the free Build Tools, with the "Desktop development with C++" workload. Tested with Build Tools 2026 (toolset v145).
- SWIG 4.x. Either install it with `choco install swig` (needs admin), or unzip [swigwin](https://www.swig.org/download.html) anywhere and set `SWIG` to the path of `swig.exe` (no admin needed).
- 64-bit Python 3.10+. Tested with 3.14.
- Git

Activate PhoneSimul's virtualenv (or set `PYTHON` to its `python.exe`) and run the script. It does not need a Developer PowerShell:

```powershell
.venv\Scripts\activate
$env:SWIG = "C:\tools\swigwin-4.4.1\swig.exe"     # only if swig is not on PATH
powershell -ExecutionPolicy Bypass -File scripts\build_pjsip.ps1
```

The script clones PJSIP into `%LOCALAPPDATA%\PhoneSimul\build` (override with `BUILD_DIR`) and builds it in about 10 minutes. Then it installs `pjsua2` into the active Python and checks that it imports. Rerunning it only rebuilds what changed. It handles three things PJSIP's own Windows build does not:

- PJSIP's Visual Studio projects hard-code the VS 2015 toolset (`v140`). The script passes the toolset of your Visual Studio instead (override with `PLATFORM_TOOLSET`).
- It builds the `Release-Dynamic` configuration (`/MD`, like Python). The plain `Release` configuration (`/MT`) cannot be linked into a Python extension.
- PJSIP's `swig/python/setup.py` needs `make`, so the script links the module with `scripts\pjsua2_setup_win.py` instead.

### Verify

```bash
phonesimul version
# phonesimul 0.2.0
# pjsip 2.15.1
```

`pjsip not installed (demo mode only)` means the bindings are not importable from this Python environment. Install them into the same virtualenv as PhoneSimul.

## 3. Docker

The `Dockerfile` is a multi-stage build on `python:3.12-slim`. It compiles PJSIP with `scripts/config_site.h`, installs PhoneSimul headless, and runs as the non-root user `phonesimul` with `WORKDIR /work`. The entry point is `phonesimul`.

```bash
docker build -t phonesimul .
docker run --rm phonesimul --help
docker run --rm --network host \
  -v "$PWD/configs:/work/configs:ro" -v "$PWD/scenarios:/work/scenarios:ro" -v "$PWD/results:/work/results" \
  -e PHONESIMUL_PASSWORD \
  phonesimul -c configs/example_account.yaml scenario scenarios/ \
  --report-format junit --report-file results/junit.xml
```

The build takes about 3 minutes and produces an image of about 300 MB.

**Windows without Docker Desktop**, for example when you have no admin rights: install Docker Engine inside WSL Ubuntu. This needs no Windows admin rights.

```powershell
wsl -u root -e bash -c "apt-get update && apt-get install -y docker.io docker-buildx && usermod -aG docker $(wsl -e whoami)"
wsl -e docker build -t phonesimul .        # run from the PhoneSimul folder
```

Use `--network host` on Linux: RTP uses many UDP ports, and NAT between the container and the PBX causes one-way audio. `docker-compose.yml` defines a one-shot `phonesimul` service and an example `listen` UAS service. See [deployment.md](deployment.md).

## 4. Packaged binaries

Tagged releases (`v*`) publish single-file executables for Windows, Linux and macOS, built by `scripts/package.py` (PyInstaller) in `.github/workflows/release.yml`, along with a Docker image. To build one locally:

```bash
pip install pyinstaller
python scripts/package.py
```

## 5. Upgrading from 0.1

Version 0.2 validates configuration strictly and changes a few defaults. Run `phonesimul config validate` on your existing files.

| 0.1 | 0.2 |
|---|---|
| `custom_headers:` on accounts | Now `headers:`. The old key is still accepted. Headers can also be global and carry a `methods` list |
| `nat.stun_server: "host:port"` | Now `nat.stun_servers: [...]`. A single string is still accepted |
| `register_on_start` | Unchanged; `register` is accepted as an alias |
| STUN `stun.l.google.com` and ICE on by default | Both **off** by default (they add delay and wrong addresses on LAN PBXs). Enable them explicitly when behind NAT |
| `security.srtp_mode: optional` | Default is now `disabled` |
| `${CALLEE_NUMBER}` gave the full URI | Now only the user part (`1000`). Use `${CALLEE_URI}` for the full URI |
| Unknown keys silently ignored | Unknown keys are an error (exit code 2) naming the bad key |
| `default="configs/default.yaml"` relative to the working directory | Config search order: `--config`, `$PHONESIMUL_CONFIG`, `./phonesimul.yaml`, `~/.phonesimul/config.yaml`, built-in defaults |
| PySide6 always installed | GUI needs the `gui` extra |
| Plaintext `auth_password` | Still works, with a warning. Prefer `password_env`, `password_file` or `password_keyring` |
| Scenario `wait_for_audio: {duration: N}` slept N seconds | Now returns as soon as audio is detected; `duration` is accepted as an alias for `timeout` |
