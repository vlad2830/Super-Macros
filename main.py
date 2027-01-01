from copy import deepcopy
from pathlib import Path
import logging
import os
import sys
from tempfile import TemporaryDirectory

from PySide6.QtCore import QLockFile, QStandardPaths, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from app.core.runtime import Runtime
from app.core.windows import enable_dpi
from app.services.preferences import DEFAULT, database_path, load
from app.storage.repository import Repository
from app.ui import style
from app.ui.main_window import MainWindow


def launch(root, smoke=False):
    root.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=root / "super-macros.log", encoding="utf-8", level=logging.WARNING)
    app = QApplication.instance()
    lock = QLockFile(str(root / "application.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        if not smoke:
            QMessageBox.information(None, "Super-Macros", "Super-Macros is already open. Check the system tray.")
        return 2
    try:
        try:
            settings = load(root / "settings.json")
        except (OSError, ValueError, TypeError) as exc:
            logging.exception("Could not read settings")
            QMessageBox.warning(None, "Super-Macros", f"Could not read settings. Defaults are active.\n{exc}")
            settings = deepcopy(DEFAULT)
        if smoke:
            settings.update({"tray": False, "backups": False, "notifications": False, "overlay": False})
            settings["hotkeys"] = {
                action: f"Ctrl+Alt+Shift+F{index}"
                for index, action in enumerate(("record", "play", "pause", "stop", "panic"), 19)
            }
        style.apply(app, settings)
        repo = Repository(database_path(root, settings))
        runtime = Runtime()
        window = MainWindow(root, settings, repo, runtime)
        window.show()

        def start():
            window.startup()
            if smoke:
                from concurrent.futures import ThreadPoolExecutor
                from app.core.automation import automation

                def check_automation():
                    with automation(1000) as (client, _):
                        return bool(client.GetRootElement())

                try:
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        ready = pool.submit(check_automation).result(timeout=5)
                except Exception:
                    logging.exception("UI Automation smoke check failed")
                    ready = False
                complete = set(runtime.hooks.keys.values()) == set(settings["hotkeys"])
                result = 0 if ready and window.hook_ready and complete else 3
                window.exit_app()
                app.exit(result)

        QTimer.singleShot(0, start)
        return app.exec()
    except Exception as exc:
        logging.exception("Application startup failed")
        if smoke and sys.stderr:
            import traceback

            traceback.print_exc()
        elif not smoke:
            QMessageBox.critical(None, "Super-Macros", str(exc))
        return 1
    finally:
        lock.unlock()


def main():
    enable_dpi()
    app = QApplication([sys.argv[0]])
    app.setApplicationName("Super-Macros")
    app.setOrganizationName("Super-Macros")
    app.setQuitOnLastWindowClosed(False)

    def report_error(exc_type, exc, traceback):
        logging.error("Unhandled exception", exc_info=(exc_type, exc, traceback))

    sys.excepthook = report_error
    if "--smoke-test" in sys.argv:
        with TemporaryDirectory(prefix="Super-Macros-test-") as directory:
            try:
                return launch(Path(directory), smoke=True)
            finally:
                logging.shutdown()
    location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
    if os.environ.get("LOCALAPPDATA"):
        location = str(Path(os.environ["LOCALAPPDATA"]) / "Super-Macros")
    return launch(Path(location))


if __name__ == "__main__":
    raise SystemExit(main())
