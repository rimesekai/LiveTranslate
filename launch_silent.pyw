import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def ollama_up() -> bool:
    try:
        with NO_PROXY.open("http://127.0.0.1:11434/api/tags", timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def ensure_ollama():
    if ollama_up():
        return
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        subprocess.Popen(
            ["ollama", "serve"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            creationflags=flags,
        )
        for _ in range(10):
            time.sleep(0.3)
            if ollama_up():
                break
    except Exception:
        pass


def main():
    os.chdir(str(ROOT))
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    logs_dir = ROOT / "logs"
    logs_dir.mkdir(exist_ok=True)
    if sys.stdout is None or sys.stderr is None:
        stdio_log = open(logs_dir / "launcher_stdio.log", "w", encoding="utf-8")
        if sys.stdout is None:
            sys.stdout = stdio_log
        if sys.stderr is None:
            sys.stderr = stdio_log

    ensure_ollama()

    import main as app_main
    app_main.main()


if __name__ == "__main__":
    main()
