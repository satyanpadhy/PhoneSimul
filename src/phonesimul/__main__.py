"""Entry point: `phonesimul` opens the GUI, `phonesimul <command> ...` runs the CLI.

phonesimul                       GUI
phonesimul --demo                GUI with a simulated SIP peer
phonesimul --config my.yaml      GUI with a specific config
phonesimul call sip:1000@pbx     CLI (any CLI command, or --cli for the old style)
"""

from __future__ import annotations

import sys

CLI_COMMANDS = {
    "call", "scenario", "loadtest", "listen", "register", "devices", "config", "speech", "version",
    "--help", "-h", "--version",
}  # fmt: skip


def _wants_cli(argv: list[str]) -> bool:
    return "--cli" in argv or any(arg in CLI_COMMANDS for arg in argv)


def main() -> None:
    argv = sys.argv[1:]
    if _wants_cli(argv):
        if "--cli" in sys.argv:
            sys.argv.remove("--cli")
        from phonesimul.cli.runner import cli

        cli(prog_name="phonesimul")
        return

    try:
        from phonesimul.gui.main_window import launch_gui
    except ImportError as exc:
        if "PySide6" not in str(exc):
            raise
        print(
            "The GUI needs PySide6: pip install 'phonesimul[gui]'\n"
            "For headless use run a CLI command, e.g.: phonesimul --help",
            file=sys.stderr,
        )
        sys.exit(3)

    config_path = None
    if "--config" in argv or "-c" in argv:
        flag = "--config" if "--config" in argv else "-c"
        idx = argv.index(flag)
        if idx + 1 < len(argv):
            config_path = argv[idx + 1]
    launch_gui(config_path=config_path, demo="--demo" in argv)


if __name__ == "__main__":
    main()
