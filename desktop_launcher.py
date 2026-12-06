"""Launcher local silencioso para o aplicativo Desktop Minha Financeira (Electron + FastAPI + SQLite)."""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
import webbrowser


def _configure_console_utf8() -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


_configure_console_utf8()

if getattr(sys, "frozen", False):
    ROOT_DIR = sys._MEIPASS  # type: ignore[attr-defined]
else:
    ROOT_DIR = os.path.dirname(os.path.abspath(__file__))

os.environ.setdefault("MINHA_FINANCEIRA_DESKTOP_MODE", "1")
os.environ["CLOUD_CONTAINER"] = "0"
os.environ.pop("RENDER", None)
os.environ.pop("RENDER_SERVICE_ID", None)

backend_path = os.path.join(ROOT_DIR, "backend")
if backend_path not in sys.path:
    sys.path.insert(0, backend_path)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import uvicorn  # noqa: E402
from backend.main import app  # noqa: E402


def encontrar_porta_livre(porta_preferida: int = 18520) -> int:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", porta_preferida))
            return porta_preferida
    except OSError:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])


def abrir_navegador(porta: int) -> None:
    time.sleep(1.5)
    url = f"http://127.0.0.1:{porta}"
    try:
        webbrowser.open(url)
    except Exception:
        print(f"Acesse em: {url}")


def main() -> None:
    porta_env = int(os.environ.get("MINHA_FINANCEIRA_PORT") or 18520)
    porta = encontrar_porta_livre(porta_env)
    data_dir = (os.environ.get("MINHA_FINANCEIRA_DATA_DIR") or "").strip()
    if data_dir:
        try:
            os.makedirs(data_dir, exist_ok=True)
            with open(os.path.join(data_dir, ".backend_port"), "w", encoding="utf-8") as fh:
                fh.write(str(porta))
        except OSError:
            pass
    print("=" * 60)
    print("   MINHA FINANCEIRA - SISTEMA DESKTOP LOCAL")
    print("=" * 60)
    print(f"Servidor local ativo em: http://127.0.0.1:{porta}", flush=True)

    no_browser = os.environ.get("MINHA_FINANCEIRA_NO_BROWSER", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    if not no_browser:
        threading.Thread(target=abrir_navegador, args=(porta,), daemon=True).start()

    uvicorn.run(app, host="127.0.0.1", port=porta, log_level="warning")


if __name__ == "__main__":
    main()
