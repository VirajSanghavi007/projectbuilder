"""python -m projectbuilder [--port 8765] [--no-browser]: run the app on 127.0.0.1 only and open the browser.

PB_ROOT (default: the repository) is where projects/, lessons/ and corrections/ live.
"""

from __future__ import annotations

import argparse
import os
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


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m projectbuilder")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args(argv)
    app = build_app()
    if not a.no_browser:
        webbrowser.open(f"http://{HOST}:{a.port}/")
    uvicorn.run(app, host=HOST, port=a.port)


if __name__ == "__main__":
    main()
