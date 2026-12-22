"""Launch the bundled E-Medic application in a native Windows window."""

import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from threading import Thread
from time import monotonic, sleep
from urllib.error import URLError
from urllib.request import urlopen


def run():
    os.environ["EMEDIX_DESKTOP"] = "1"
    from app.core.config import BACKEND_DIR, BASE_DIR, BUNDLE_DIR, PROFILE_DB, DATA_DIR

    # Resolve current-directory consumers such as pydantic-settings just as in dev.
    os.chdir(BACKEND_DIR if BACKEND_DIR.is_dir() else BASE_DIR)
    os.environ.setdefault("PYWEBVIEW_LOG", "warning")
    import uvicorn
    import webview  # type: ignore[import-not-found]
    from app.main import app

    if not (BUNDLE_DIR / "ui" / "index.html").is_file():
        raise RuntimeError("The bundled React UI is missing. Run build_exe.bat.")

    # Scope the console suppression to this desktop process.
    if sys.platform == "win32":
        class DesktopPopen(subprocess.Popen):
            def __init__(self, *args, creationflags=0, **kwargs):
                super().__init__(*args, creationflags=creationflags | subprocess.CREATE_NO_WINDOW, **kwargs)

        subprocess.Popen = DesktopPopen

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if sys.platform == "win32":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        listener.listen()
        url = f"http://127.0.0.1:{port}"
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", timeout_graceful_shutdown=5)
        server = uvicorn.Server(config)
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        logging.info("Starting %s with BASE_DIR=%s PROFILE_DB=%s DATA_DIR=%s source_drive=%s",
                     url, BASE_DIR, PROFILE_DB, DATA_DIR, BASE_DIR.drive.rstrip(":"))
        worker.start()
        try:
            deadline = monotonic() + 30
            while worker.is_alive() and monotonic() < deadline:
                try:
                    with urlopen(url + "/health", timeout=0.5) as response:
                        if response.status == 200:
                            break
                except (OSError, URLError):
                    sleep(0.1)
            else:
                raise RuntimeError("The local E-Medic server could not start.")

            window = webview.create_window("Trident Skiode — E-Medic", url, width=1366, height=768,
                                  min_size=(1024, 680), resizable=True, maximized=True)
            maximize = getattr(window, "maximize", None)
            if callable(maximize):
                window.events.shown += maximize
            webview.start(gui="edgechromium")
        finally:
            server.should_exit = True
            worker.join(10)


def main():
    log_dir = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "E-Medix"
    log_dir.mkdir(parents=True, exist_ok=True)
    with (log_dir / "desktop.log").open("a", encoding="utf-8", buffering=1) as log:
        original_out, original_err = sys.stdout, sys.stderr
        if sys.stdout is None:
            sys.stdout = log
        if sys.stderr is None:
            sys.stderr = log
        logging.basicConfig(stream=log, level=logging.INFO, format="%(asctime)s %(message)s")
        try:
            run()
        except Exception as error:
            logging.exception("Desktop startup failed")
            if sys.platform == "win32":
                import ctypes
                ctypes.windll.user32.MessageBoxW(None, f"{error}\n\nLog: {log.name}", "E-Medix", 0x10)
            return 1
        finally:
            sys.stdout, sys.stderr = original_out, original_err
    return 0


if __name__ == "__main__":
    sys.exit(main())
