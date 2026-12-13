"""Build and install the pjsua2 Python module with MSVC (Windows).

PJSIP's own pjsip-apps/src/swig/python/setup.py only works with make (Linux, macOS,
MinGW): it reads compiler flags from helper.mak and needs MSYSTEM. This replacement
links the libraries produced by the Visual Studio solution instead.

Called by scripts/build_pjsip.ps1 from pjsip-apps/src/swig/python, after MSBuild
(Release-Dynamic|x64, i.e. /MD like Python itself) and SWIG have run:

    set PJDIR=<pjproject root>
    python <this file> install       (or: pip install via build_pjsip.ps1)
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from setuptools import Extension, setup

PJDIR = Path(os.environ.get("PJDIR", Path.cwd() / "../../../..")).resolve()
CONFIG = os.environ.get("PJ_CONFIG", "Release-Dynamic")


def _version() -> str:
    text = (PJDIR / "version.mak").read_text()
    parts = {k: v.strip() for k, v in re.findall(r"^export PJ_VERSION_(\w+)[ \t]*:?=[ \t]*(.*)$", text, re.M)}
    version = f"{parts['MAJOR']}.{parts['MINOR']}"
    if parts.get("REV"):
        version += f".{parts['REV']}"
    return version + parts.get("SUFFIX", "")


def _lib(folder: str, prefix: str) -> str:
    """Name (without .lib) of the x64 library built for CONFIG in PJDIR/<folder>."""
    matches = sorted((PJDIR / folder).glob(f"{prefix}-x86_64-x64-vc*-{CONFIG}.lib"))
    if not matches:
        sys.exit(f"{prefix}*-{CONFIG}.lib not found in {PJDIR / folder}: build the solution first")
    return matches[-1].stem


INCLUDES = [str(PJDIR / d / "include") for d in ("pjlib", "pjlib-util", "pjmedia", "pjsip", "pjnath")]
SYSTEM_LIBS = ["Iphlpapi", "dsound", "dxguid", "netapi32", "mswsock", "ws2_32", "ole32", "user32",
               "gdi32", "advapi32", "winmm"]  # fmt: skip

setup(
    name="pjsua2",
    version=_version(),
    description="SIP User Agent Library based on PJSIP",
    url="https://www.pjsip.org",
    ext_modules=[
        Extension(
            "_pjsua2",
            ["pjsua2_wrap.cpp"],
            include_dirs=INCLUDES,
            define_macros=[("PJ_WIN64", "1"), ("PJ_M_X86_64", "1"), ("NDEBUG", None)],
            library_dirs=[str(PJDIR / "lib"), str(PJDIR / "pjsip" / "lib")],
            libraries=[_lib("pjsip/lib", "pjsua2-lib"), _lib("lib", "libpjproject"), *SYSTEM_LIBS],
            extra_compile_args=["/EHsc", "/bigobj", "/O2"],
        )
    ],
    py_modules=["pjsua2"],
)
