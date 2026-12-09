"""Start a project hands-free and watch it in the browser:

    python -m projectbuilder.autorun --dwg <file.dwg> --prompt "<what a client would write>" [--name yugee-run]

It starts ProjectBuilder in its own window (Ctrl+C there stops it), creates the project with the drawing and the
prompt, starts step 1 and opens the browser on that project. The review gates stay yours: approve, answer and fix
in the browser as usual. Without --start-server it uses a ProjectBuilder already running on --port.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from urllib.parse import quote

import httpx

from projectbuilder import llm
from projectbuilder.__main__ import HOST, free_port, port_in_use

REPO = Path(__file__).resolve().parents[1]
YUGEE_DWG = REPO / "data" / "Yugee_Yugeen_RECTANGULAR_Dome_skylight_R01.dwg"
YUGEE_PROMPT = ("Rectangular dome skylight for Yugee in Mumbai, India. Steel structure with glass panels, sitting on "
                "the roof at about +17.1 m. Make the drawing and the 3D model, then cover the glass panels with BIPV "
                "and work out the yield and the cost.")


def unique_name(base: str, taken: set[str]) -> str:
    """base itself if free, else base-2, base-3, ..."""
    if base not in taken:
        return base
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


def project_url(port: int, name: str) -> str:
    return f"http://{HOST}:{port}/#project={quote(name)}"


def start_server(port: int, provider: str | None) -> subprocess.Popen:
    env = dict(os.environ)
    if provider:
        env["PB_PROVIDER"] = provider
    flags = subprocess.CREATE_NEW_CONSOLE if sys.platform == "win32" else 0
    return subprocess.Popen([sys.executable, "-m", "projectbuilder", "--port", str(port), "--no-browser"],
                            cwd=REPO, env=env, creationflags=flags)


def wait_ready(base: str, timeout: float = 60, sleep=time.sleep) -> None:
    end = time.monotonic() + timeout
    while True:
        try:
            if httpx.get(f"{base}/api/projects", timeout=2).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        if time.monotonic() > end:
            raise RuntimeError(f"ProjectBuilder did not answer on {base} within {timeout:.0f} s")
        sleep(0.3)


def create_and_start(base: str, name: str, prompt: str, dwg: Path, start: bool = True) -> str:
    """Create the project (a free name based on name) and start step 1; returns the name used."""
    with httpx.Client(base_url=base, timeout=120, headers={"Origin": base}) as c:
        taken = {p["name"] for p in c.get("/api/projects").raise_for_status().json()}
        name = unique_name(name, taken)
        with open(dwg, "rb") as f:
            r = c.post("/api/projects", data={"name": name, "prompt": prompt},
                       files={"dwg": (dwg.name, f, "application/octet-stream")})
        if r.status_code != 200:
            raise RuntimeError(f"could not create the project: {r.text}")
        if start:
            r = c.post(f"/api/projects/{quote(name)}/start")
            if r.status_code != 200:
                raise RuntimeError(f"could not start step 1: {r.text}")
    return name


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m projectbuilder.autorun")
    ap.add_argument("--dwg", type=Path, default=YUGEE_DWG)
    ap.add_argument("--prompt", default=YUGEE_PROMPT)
    ap.add_argument("--name", default="yugee-run")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--provider", choices=llm.PROVIDERS, default="claude")
    ap.add_argument("--use-running", action="store_true", help="use a ProjectBuilder already running on --port")
    ap.add_argument("--no-start", action="store_true", help="create the project but do not start step 1")
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args(argv)
    if not a.dwg.is_file():
        print(f"No drawing at {a.dwg}", file=sys.stderr)
        return 2
    port = a.port
    if not a.use_running:
        if port_in_use(port):
            port = free_port(port + 1)
            if port is None:
                print("No free port found", file=sys.stderr)
                return 2
        llm.load_saved_keys()
        start_server(port, a.provider)
        print(f"Started ProjectBuilder on port {port} in its own window (Ctrl+C there stops it).")
    base = f"http://{HOST}:{port}"
    try:
        wait_ready(base)
        name = create_and_start(base, a.name, a.prompt, a.dwg, start=not a.no_start)
    except RuntimeError as e:
        print(e, file=sys.stderr)
        return 1
    url = project_url(port, name)
    print(f"Project {name!r} created" + ("" if a.no_start else ", step 1 started") + f". Watch it at {url}")
    if not a.no_browser:
        webbrowser.open(url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
