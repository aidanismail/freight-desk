"""Run the React and FastAPI development servers together."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from time import monotonic, sleep
from urllib.error import URLError
from urllib.request import urlopen

from dotenv import dotenv_values


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src"
HOST, UI_PORT, API_PORT = "127.0.0.1", 5173, 8001
DATABASE_URL = "FREIGHT_DESK_DATABASE_URL"
CATALOG_PASSWORD = "FREIGHT_DESK_CATALOG_PASSWORD"


def wait_for_api(process):
    deadline = monotonic() + 30
    url = f"http://{HOST}:{API_PORT}/api/v1/health"
    while process.poll() is None and monotonic() < deadline:
        try:
            with urlopen(url, timeout=1):
                return True
        except (URLError, TimeoutError):
            sleep(0.25)
    return False


def stop(process):
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
    else:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def python_files():
    files = {}
    for path in SOURCE.rglob("*.py"):
        try:
            files[path] = path.stat().st_mtime_ns
        except FileNotFoundError:
            continue
    return files


def api_environment():
    env = os.environ.copy()
    config = ROOT / "runtime/catalog-supabase.json"
    if not env.get(DATABASE_URL) and config.is_file():
        try:
            saved = json.loads(config.read_text(encoding="utf-8-sig"))
            database_url = saved["database_url"]
            if not isinstance(database_url, str) or not database_url.strip():
                raise ValueError
            if saved.get("catalog_password") is not None and not isinstance(saved["catalog_password"], str):
                raise ValueError
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ValueError("Periksa konfigurasi Supabase di runtime/catalog-supabase.json.") from error
        env[DATABASE_URL] = database_url
        if saved.get("catalog_password"):
            env.setdefault(CATALOG_PASSWORD, saved["catalog_password"])
    settings = dotenv_values(ROOT / ".env", encoding="utf-8-sig", interpolate=False)
    if (password := settings.get(CATALOG_PASSWORD)) is not None:
        env[CATALOG_PASSWORD] = password
    return env


def start_api():
    return subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "freight_desk.api.main:app", "--app-dir", str(SOURCE),
         "--host", HOST, "--port", str(API_PORT)],
        cwd=ROOT, env=api_environment(),
    )


def main():
    node = shutil.which("node")
    frontend = ROOT / "frontend"
    vite = frontend / "node_modules/vite/bin/vite.js"
    if node is None or not vite.is_file():
        print("Install Node.js dan jalankan npm --prefix frontend ci sebelum memulai.", file=sys.stderr)
        return 1
    for port in (UI_PORT, API_PORT):
        with socket.socket() as probe:
            if probe.connect_ex((HOST, port)) == 0:
                print(f"Port {port} sudah dipakai. Hentikan server dev lama terlebih dahulu.", file=sys.stderr)
                return 1

    env = {**os.environ, "FREIGHT_DESK_DEV_API_ORIGIN": f"http://{HOST}:{API_PORT}"}
    env.pop(CATALOG_PASSWORD, None)
    env.pop(DATABASE_URL, None)
    source_files = python_files()
    api, ui = None, None
    try:
        api = start_api()
        if not wait_for_api(api):
            print("FastAPI gagal siap. Periksa pesan di terminal.", file=sys.stderr)
            return 1
        ui = subprocess.Popen([node, str(vite), "--host", HOST, "--port", str(UI_PORT), "--strictPort"],
                              cwd=frontend, env=env)
        print(f"Buka http://{HOST}:{UI_PORT} untuk edit dengan hot reload. Ctrl+C untuk berhenti.", flush=True)
        while ui.poll() is None:
            sleep(0.5)
            current_files = python_files()
            if current_files != source_files:
                print("File Python berubah. Memulai ulang FastAPI…", flush=True)
                stop(api)
                api = start_api()
                source_files = current_files
        return ui.returncode or 1
    except KeyboardInterrupt:
        return 0
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    finally:
        for process in (ui, api):
            if process is not None:
                stop(process)


if __name__ == "__main__":
    sys.exit(main())
