"""Build a single-file PhoneSimul executable with PyInstaller.

    pip install ".[gui,package]"      # plus a working pjsua2 build in the same Python
    python scripts/package.py         # -> dist/phonesimul[.exe]
    python scripts/package.py --cli   # headless build without Qt (smaller)

The pjsua2 extension and its shared libraries are bundled when importable.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEP = ";" if os.name == "nt" else ":"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cli", action="store_true", help="exclude the GUI (no PySide6)")
    parser.add_argument("--name", default="phonesimul")
    args = parser.parse_args()

    if importlib.util.find_spec("PyInstaller") is None:
        print("PyInstaller missing: pip install '.[package]'", file=sys.stderr)
        return 2
    if importlib.util.find_spec("pjsua2") is None:
        print("WARNING: pjsua2 not importable - the binary will only run in --demo mode", file=sys.stderr)

    pkg = ROOT / "src" / "phonesimul"
    cmd = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile",
        "--name", args.name,
        "--paths", str(ROOT / "src"),
        "--add-data", f"{pkg / 'data'}{SEP}phonesimul/data",
        "--add-data", f"{ROOT / 'configs'}{SEP}configs",
        "--add-data", f"{ROOT / 'scenarios'}{SEP}scenarios",
        "--collect-submodules", "phonesimul",
        "--hidden-import", "pjsua2",
    ]
    if args.cli:
        cmd += ["--exclude-module", "PySide6", "--exclude-module", "phonesimul.gui", "--console"]
    else:
        cmd += ["--add-data", f"{pkg / 'gui' / 'resources'}{SEP}phonesimul/gui/resources"]
    cmd.append(str(pkg / "__main__.py"))
    print(" ".join(cmd))
    result = subprocess.run(cmd, cwd=ROOT, check=False)
    if result.returncode == 0:
        exe = ROOT / "dist" / (args.name + (".exe" if platform.system() == "Windows" else ""))
        print(f"Built {exe}")
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
