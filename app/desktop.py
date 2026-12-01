"""Desktop application launcher with PyWebView, system tray (pystray), and local runtime."""

from __future__ import annotations

import ctypes
import json
import logging
import os
import secrets
import socket
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Callable

import uvicorn

from app.core.db import open_database, resolve_data_dir
from app.main import create_app, resolve_public_dir
from app.services.runtime_manager import LocalRuntimeManager, find_available_port

logger = logging.getLogger("contabilizazap.desktop")

IPC_FILENAME = "desktop_ipc.json"


def _show_error_dialog(title: str, message: str) -> None:
    """Display a native Windows error dialog when running without a console."""
    if sys.platform == "win32":
        try:
            ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)
            return
        except Exception:
            pass
    print(f"{title}: {message}", file=sys.stderr)


def _try_activate_existing_instance(ipc_path: Path, timeout_s: float = 1.5) -> bool:
    """Signal an already-running desktop instance to show its window.

    Returns True if an existing instance acknowledged the signal, False otherwise.
    """
    if not ipc_path.is_file():
        return False
    try:
        payload = json.loads(ipc_path.read_text(encoding="utf-8"))
        port = int(payload["port"])
        token = str(payload["token"])
    except Exception:
        return False

    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout_s) as sock:
            sock.settimeout(timeout_s)
            sock.sendall(f"SHOW {token}\n".encode("utf-8"))
            reply = sock.recv(64)
            return reply.strip() == b"OK"
    except OSError:
        return False


class _SingleInstanceServer:
    """Loopback TCP listener that accepts SHOW commands from secondary launches."""

    def __init__(self, ipc_path: Path, on_show: Callable[[], None]) -> None:
        self.ipc_path = ipc_path
        self.on_show = on_show
        self.token = secrets.token_hex(16)
        self._stop = threading.Event()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(5)
        self._sock.settimeout(0.5)
        self.port = int(self._sock.getsockname()[1])

        self.ipc_path.parent.mkdir(parents=True, exist_ok=True)
        self.ipc_path.write_text(
            json.dumps({"port": self.port, "token": self.token}),
            encoding="utf-8",
        )
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        expected = f"SHOW {self.token}"
        while not self._stop.is_set():
            try:
                conn, _addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                try:
                    conn.settimeout(1.0)
                    data = conn.recv(256).decode("utf-8", errors="replace").strip()
                    if data == expected:
                        conn.sendall(b"OK\n")
                        try:
                            self.on_show()
                        except Exception:
                            logger.exception("Erro ao restaurar janela principal")
                except OSError:
                    pass

    def close(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        try:
            if self.ipc_path.is_file():
                current = json.loads(self.ipc_path.read_text(encoding="utf-8"))
                if current.get("token") == self.token:
                    self.ipc_path.unlink(missing_ok=True)
        except Exception:
            pass


def _create_tray_image():
    from PIL import Image, ImageDraw

    ico_path = resolve_public_dir() / "favicon.ico"
    if ico_path.is_file():
        try:
            return Image.open(ico_path)
        except Exception:
            pass

    img = Image.new("RGBA", (64, 64), (16, 185, 129, 255))
    draw = ImageDraw.Draw(img)
    draw.ellipse((8, 8, 56, 56), fill=(5, 150, 105, 255))
    draw.text((22, 18), "C", fill=(255, 255, 255, 255))
    return img


def main() -> None:
    """Launch ContabilizaZap desktop window, tray icon, and local Evolution runtime."""
    os.environ.setdefault("CONTABILIZAZAP_DESKTOP_MODE", "1")
    os.environ.setdefault("CONTABILIZAZAP_ENFORCE_LICENSE", "1")
    os.environ["HOST"] = "127.0.0.1"

    data_dir = resolve_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    ipc_path = data_dir.parent / IPC_FILENAME

    if _try_activate_existing_instance(ipc_path):
        return

    state: dict[str, object] = {"quitting": False, "window": None, "pending_show": False}

    def show_main_window() -> None:
        win = state["window"]
        if win is None:
            state["pending_show"] = True
            return
        win.show()
        try:
            win.restore()
        except Exception:
            pass

    ipc_server = _SingleInstanceServer(ipc_path, on_show=show_main_window)
    runtime_mgr: LocalRuntimeManager | None = None
    server: uvicorn.Server | None = None

    try:
        db = open_database(data_dir / "balcao.sqlite")

        runtime_mgr = LocalRuntimeManager()
        runtime_mgr.start(db)

        port = find_available_port(int(os.environ.get("PORT", "3000")), host="127.0.0.1")
        application = create_app(db=db, enable_scheduler=True)

        config = uvicorn.Config(
            application,
            host="127.0.0.1",
            port=port,
            log_level="warning",
        )
        server = uvicorn.Server(config)
        server_thread = threading.Thread(target=server.run, daemon=True)
        server_thread.start()

        # Wait briefly for Uvicorn socket readiness
        deadline = time.monotonic() + 15.0
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.1)

        import pystray
        import webview

        window = webview.create_window(
            "ContabilizaZap — Lembretes Contábeis",
            f"http://127.0.0.1:{port}/",
            width=1280,
            height=820,
            min_size=(960, 640),
        )
        state["window"] = window

        def on_closing() -> bool:
            if state["quitting"]:
                return True
            window.hide()
            return False

        window.events.closing += on_closing

        def on_open(_icon, _item) -> None:
            show_main_window()

        def on_exit(icon, _item) -> None:
            state["quitting"] = True
            icon.stop()
            try:
                window.destroy()
            except Exception:
                pass
            ipc_server.close()
            if server is not None:
                server.should_exit = True
            if runtime_mgr is not None:
                runtime_mgr.stop()
            sys.exit(0)

        tray_icon = pystray.Icon(
            "ContabilizaZap",
            _create_tray_image(),
            "ContabilizaZap — Lembretes Contábeis",
            menu=pystray.Menu(
                pystray.MenuItem("Abrir ContabilizaZap", on_open, default=True),
                pystray.MenuItem("Sair completamente", on_exit),
            ),
        )

        tray_thread = threading.Thread(target=tray_icon.run, daemon=True)
        tray_thread.start()

        if state["pending_show"]:
            show_main_window()

        webview.start()
    except Exception as exc:
        err_log = data_dir.parent / "desktop_error.log"
        try:
            err_log.write_text(traceback.format_exc(), encoding="utf-8")
        except OSError:
            pass
        _show_error_dialog(
            "ContabilizaZap — Erro ao iniciar",
            f"Não foi possível iniciar o ContabilizaZap:\n{exc}\n\nDetalhes salvos em:\n{err_log}",
        )
        raise
    finally:
        ipc_server.close()
        if server is not None:
            server.should_exit = True
        if runtime_mgr is not None:
            runtime_mgr.stop()


if __name__ == "__main__":
    main()
