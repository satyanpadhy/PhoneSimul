# Build PJSIP with Python bindings (pjsua2) on Windows for the active Python.
#
# Requirements: Visual Studio 2019+ (or Build Tools) with "Desktop development with C++", Git,
#               SWIG 4.x (choco install swig, or unzip swigwin and set SWIG=<path to swig.exe>),
#               Python 3.10+ x64. Activate PhoneSimul's virtualenv first, or set PYTHON.
# Optional:     OpenSSL for TLS/SRTP-SDES key exchange (set OPENSSL_DIR).
#
# Usage:  powershell -ExecutionPolicy Bypass -File scripts\build_pjsip.ps1
# Env:    PJSIP_VERSION (default 2.15.1), BUILD_DIR (default %LOCALAPPDATA%\PhoneSimul\build\pjproject-<version>),
#         SWIG (default: swig on PATH), PYTHON (default: python on PATH), PLATFORM_TOOLSET (default: from VS version)
#
# Notes:
# - PJSIP's Visual Studio projects hard-code the VS 2015 toolset (v140); the toolset of the installed
#   Visual Studio is passed on the command line instead.
# - The Release-Dynamic configuration is built: it uses the DLL C runtime (/MD), like Python itself.
#   The plain Release configuration (/MT) cannot be linked into a Python extension.
# - PJSIP's own swig/python/setup.py needs make (Linux/macOS/MinGW), so scripts\pjsua2_setup_win.py
#   is used to link the module with MSVC.

$ErrorActionPreference = "Stop"
$PJSIP_VERSION = if ($env:PJSIP_VERSION) { $env:PJSIP_VERSION } else { "2.15.1" }
$BUILD_DIR = if ($env:BUILD_DIR) { $env:BUILD_DIR } else { Join-Path $env:LOCALAPPDATA "PhoneSimul\build\pjproject-$PJSIP_VERSION" }
$SWIG = if ($env:SWIG) { $env:SWIG } else { "swig" }
$PYTHON = if ($env:PYTHON) { $env:PYTHON } else { "python" }
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path

foreach ($tool in @("git", $SWIG, $PYTHON)) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "$tool not found (see the requirements at the top of this script)" }
}
$pyInfo = & $PYTHON -c "import struct, sys; print(struct.calcsize('P') * 8, sys.executable)"
if (-not $pyInfo.StartsWith("64 ")) { throw "64-bit Python required, got: $pyInfo" }

$vsWhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
if (-not (Test-Path $vsWhere)) { throw "Visual Studio not found. Install VS 2019+ with the C++ workload." }
$vsPath = & $vsWhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vsPath) { throw "Visual Studio C++ tools (x64) not found. Add the 'Desktop development with C++' workload." }
$vsMajor = [int](& $vsWhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationVersion).Split(".")[0]
$toolset = if ($env:PLATFORM_TOOLSET) { $env:PLATFORM_TOOLSET } else {
    switch ($vsMajor) { 16 { "v142" } 17 { "v143" } 18 { "v145" } default { throw "Unknown Visual Studio $vsMajor; set PLATFORM_TOOLSET" } }
}
$msbuild = Join-Path $vsPath "MSBuild\Current\Bin\MSBuild.exe"

Write-Host "== Building PJSIP $PJSIP_VERSION ($toolset, Release-Dynamic x64) for $pyInfo in $BUILD_DIR"
if (-not (Test-Path (Join-Path $BUILD_DIR ".git"))) {
    git clone --depth 1 --branch $PJSIP_VERSION https://github.com/pjsip/pjproject.git $BUILD_DIR
    if ($LASTEXITCODE -ne 0) { throw "git clone failed" }
}
Set-Location $BUILD_DIR

# Raised limits for load testing (see scripts\config_site.h)
Copy-Item (Join-Path $ScriptDir "config_site.h") "pjlib\include\pj\config_site.h" -Force

# Newest solution by number (a name sort would pick pjproject-vs8.sln, a VS 2005 file, over vs14)
$sln = Get-ChildItem -Filter "pjproject-vs*.sln" | Sort-Object { [int]($_.BaseName -replace "\D", "") } -Descending | Select-Object -First 1
if (-not $sln) { throw "No pjproject-vs*.sln found in $BUILD_DIR" }
& $msbuild $sln.FullName /p:Configuration=Release-Dynamic /p:Platform=x64 /p:PlatformToolset=$toolset /m /v:minimal /nologo
if ($LASTEXITCODE -ne 0) { throw "MSBuild failed" }

Set-Location "pjsip-apps\src\swig\python"
# -threads: release the GIL inside PJSIP calls so other Python threads keep running.
# The -I arguments are quoted: Windows PowerShell splits unquoted "-I../path" at the dot.
$swigIncludes = "pjlib", "pjlib-util", "pjmedia", "pjsip", "pjnath" | ForEach-Object { "-I../../../../$_/include" }
& $SWIG -python -c++ -threads @swigIncludes -o "pjsua2_wrap.cpp" "../pjsua2.i"
if ($LASTEXITCODE -ne 0) { throw "SWIG failed" }

Copy-Item (Join-Path $ScriptDir "pjsua2_setup_win.py") "setup.py" -Force
$env:PJDIR = $BUILD_DIR
& $PYTHON -m pip install .
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

Set-Location $env:TEMP   # import the installed module, not the build folder's pjsua2.py
& $PYTHON -c "import pjsua2 as pj; ep = pj.Endpoint(); ep.libCreate(); print('pjsua2', ep.libVersion().full); ep.libDestroy()"
if ($LASTEXITCODE -ne 0) { throw "pjsua2 import test failed" }
Write-Host "== Done. Run: phonesimul version"
