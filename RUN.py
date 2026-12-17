"""
StreamCheck web launcher.

Usage:
  py -3.11 RUN.py web       Flask web UI (opens browser, port 8766)
  py -3.11 RUN.py tests     run the API test suite
  py -3.11 RUN.py install   install/refresh Python dependencies
  py -3.11 RUN.py doctor    show versions and paths

With no argument, an interactive menu is shown. StreamCheck is web-only;
``source\\streamcheck_core.py`` is the shared scanning engine that
``StreamCheckWeb.py`` imports.
"""

import os
import subprocess
import sys
import threading
import webbrowser

ROOT = os.path.dirname(os.path.abspath(__file__))
SOURCE = os.path.join(ROOT, "source")
DATA = os.path.join(ROOT, "data")
TESTS = os.path.join(ROOT, "tests")

# Keep all settings, caches and logs inside this backup folder.
os.makedirs(DATA, exist_ok=True)
os.environ["APPDATA"] = DATA
sys.path.insert(0, SOURCE)

REQUIRED = ["flask", "requests", "waitress", "rapidfuzz", "openpyxl", "PIL"]
OPTIONAL = ["mutagen", "ytmusicapi"]


def missing_modules():
    missing = []
    for name in REQUIRED:
        try:
            __import__(name)
        except ImportError:
            missing.append(name)
    return missing


def install():
    print("Installing dependencies with the active Python...")
    result = subprocess.run(
        [sys.executable, "-m", "pip", "install", "-r",
         os.path.join(ROOT, "requirements.txt")],
        cwd=ROOT,
    )
    return result.returncode == 0


def ensure_dependencies():
    missing = missing_modules()
    if not missing:
        return True
    print("Missing: " + ", ".join(missing))
    answer = input("Install them now? [Y/n] ").strip().lower()
    if answer and not answer.startswith("y"):
        return False
    return install()


def run_web():
    import socket

    import StreamCheckWeb as web
    port = int(os.environ.get("STREAMCHECK_PORT", web.PORT))
    host = os.environ.get("STREAMCHECK_HOST", web.HOST)
    url = f"http://{host}:{port}"
    # Refuse to start a second copy: on Windows both can bind the same port
    # (SO_REUSEADDR), and requests then randomly hit a stale process running
    # old code. A connect probe is reliable where a bind probe is not.
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.settimeout(2)
    try:
        probe_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
        occupied = probe.connect_ex((probe_host, port)) == 0
    except OSError:
        occupied = False
    finally:
        probe.close()
    if occupied:
        print(f"StreamCheck is already running at {url}.")
        print("Close the other StreamCheck window/process first, then retry.")
        webbrowser.open(url + (f"/?token={web.TOKEN}" if web.TOKEN else ""))
        return 1
    token = web.TOKEN
    print(f"Web UI: {url}")
    if token:
        print(f"Open with: {url}/?token={token}")
    threading.Timer(1.2, lambda: webbrowser.open(
        url + (f"/?token={token}" if token else "")
    )).start()
    if web.HAVE_WAITRESS:
        web.waitress.serve(web.app, host=host, port=port, threads=32)
    else:
        web.app.run(host=host, port=port, debug=False, threaded=True)


def run_tests():
    import unittest
    suite = unittest.TestLoader().discover(
        TESTS, pattern="test_*.py", top_level_dir=TESTS
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


def doctor():
    print("Python:   ", sys.version.split()[0], sys.executable)
    print("Backup:   ", ROOT)
    print("Settings: ", DATA)
    from importlib.metadata import PackageNotFoundError, version as pkg_version
    display = {"PIL": "pillow"}
    for name in REQUIRED + OPTIONAL:
        try:
            __import__(name)
            try:
                version = pkg_version(display.get(name, name))
            except PackageNotFoundError:
                version = "installed"
            print(f"  {name:<14} {version}")
        except ImportError:
            print(f"  {name:<14} MISSING" + (" (required)" if name in REQUIRED else " (optional)"))


def menu():
    print("\nStreamCheck (web)")
    print("  1  Web UI (browser)")
    print("  2  Run API tests")
    print("  3  Install dependencies")
    print("  4  Doctor / versions")
    print("  0  Exit")
    choice = input("Select: ").strip()
    return {
        "1": run_web, "2": run_tests,
        "3": install, "4": doctor,
    }.get(choice)


def main():
    command = (sys.argv[1] if len(sys.argv) > 1 else "").lower()
    actions = {
        "web": run_web, "tests": run_tests,
        "install": install, "doctor": doctor,
    }
    if command and command not in actions:
        print(__doc__)
        return 2
    if command in ("install", "doctor"):
        return 0 if actions[command]() is not False else 1
    if not ensure_dependencies():
        print("Dependencies missing. Run: py -3.11 RUN.py install")
        return 1
    action = actions.get(command) or menu()
    if action is None:
        return 0
    result = action()
    return result if isinstance(result, int) else 0


if __name__ == "__main__":
    sys.exit(main())
