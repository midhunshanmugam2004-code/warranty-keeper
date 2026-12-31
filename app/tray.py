"""System tray companion for Windows & Linux desktops.

Keeps running in the system tray, fires native desktop notifications (30d & 7d)
for users who chose "Keep me signed in", and retries waiting emails automatically.

Install optional tray dependency on your desktop:
    pip install pystray Pillow
Run:
    python -m app.tray
"""

import logging
import threading
import webbrowser
from pathlib import Path

from pymongo.errors import PyMongoError

from app.config import get_settings
from app.db import close_db
from app.worker import run_reminder_job

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [tray] %(message)s",
)
logger = logging.getLogger(__name__)

ICON_PATH = Path(__file__).resolve().parent / "static" / "icon-192.png"


def _load_icon():
    from PIL import Image

    if ICON_PATH.is_file():
        return Image.open(ICON_PATH)
    return Image.new("RGBA", (64, 64), (37, 99, 235, 255))


def _check_once() -> None:
    try:
        run_reminder_job(
            enable_email=True,
            enable_desktop=True,
            only_keep_signed_in_for_desktop=True,
        )
    except PyMongoError as exc:
        logger.error("Tray reminder check failed (DB unreachable): %s", exc)


def main() -> None:
    try:
        import pystray
    except ImportError:
        logger.error("pystray is not installed. Run: pip install pystray Pillow")
        raise SystemExit(1)

    settings = get_settings()
    stop_event = threading.Event()
    poll_seconds = max(60, int(settings.reminder_poll_seconds))

    def _bg_loop():
        while not stop_event.is_set():
            _check_once()
            if stop_event.wait(timeout=poll_seconds):
                break

    def _open_app(icon, item):
        webbrowser.open(settings.app_base_url or "http://127.0.0.1:8000")

    def _check_now(icon, item):
        threading.Thread(target=_check_once, daemon=True).start()

    def _quit(icon, item):
        stop_event.set()
        icon.stop()

    thread = threading.Thread(target=_bg_loop, daemon=True)
    thread.start()

    menu = pystray.Menu(
        pystray.MenuItem("Open Warranty Keeper", _open_app, default=True),
        pystray.MenuItem("Check reminders now", _check_now),
        pystray.MenuItem("Quit", _quit),
    )
    tray = pystray.Icon("warranty-keeper", _load_icon(), "Warranty Keeper", menu)
    logger.info("Warranty Keeper tray started (poll every %ds).", poll_seconds)
    tray.run()

    stop_event.set()
    close_db()


if __name__ == "__main__":
    main()
