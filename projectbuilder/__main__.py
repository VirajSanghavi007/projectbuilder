"""python -m projectbuilder [--port 8765] [--no-browser]: run the app on 127.0.0.1 only and open the browser.

PB_ROOT (default: the repository) is where projects/, lessons/ and corrections/ live. API keys missing from this
terminal are taken from the saved Windows user variables (llm.load_saved_keys).
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import webbrowser
from pathlib import Path

import uvicorn

HOST = "127.0.0.1"


def build_app():
    from projectbuilder import llm
    from projectbuilder.revit_job import RevitRunner
    from projectbuilder.server import ROOT, create_app
    root = Path(os.environ.get("PB_ROOT") or ROOT)
    return create_app(root, client_factory=lambda: llm.client_for(llm.provider()),
                      revit_factory=lambda: RevitRunner(ROOT))


def port_in_use(port: int, host: str = HOST) -> bool:
    """True when something on this computer already answers on host:port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def free_port(start: int, host: str = HOST, tries: int = 50) -> int | None:
    return next((p for p in range(start, start + tries) if not port_in_use(p, host)), None)


def port_taken_message(port: int, suggestion: int | None) -> str:
    msg = (f"Port {port} is already in use on this computer, most likely by a ProjectBuilder that is still "
           f"running (an older copy, or one started from another window).\n"
           f"  To use that one, open http://{HOST}:{port}/ in your browser.\n"
           f"  To stop it, press Ctrl+C in the window where it runs.")
    if suggestion is not None:
        msg += f"\n  To start this one next to it: python -m projectbuilder --port {suggestion}"
    return msg


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m projectbuilder")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args(argv)
    if port_in_use(a.port):
        print(port_taken_message(a.port, free_port(a.port + 1)), file=sys.stderr)
        sys.exit(1)
    from projectbuilder import llm
    for name in llm.load_saved_keys():
        print(f"{name}: not set in this window, using the one saved in your Windows user settings.")
    app = build_app()
    print(f"ProjectBuilder: http://{HOST}:{a.port}/  (Ctrl+C to stop)")
    if not a.no_browser:
        webbrowser.open(f"http://{HOST}:{a.port}/")
    uvicorn.run(app, host=HOST, port=a.port)


if __name__ == "__main__":
    main()
