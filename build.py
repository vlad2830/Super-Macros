import argparse
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description="Build the Windows Super-Macros executable.")
    parser.add_argument("--onefile", action="store_true", help="Bundle the application into a single executable.")
    parser.add_argument("--output", type=Path, default=ROOT / "dist", help="Directory for the built application.")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("Build the EXE on Windows.")
    subprocess.run(
        [sys.executable, "-c", "import comtypes.client; comtypes.client.GetModule('UIAutomationCore.dll')"],
        cwd=ROOT, check=True,
    )
    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed",
        "--name", "Super-Macros", "--onefile" if args.onefile else "--onedir",
        "--distpath", str(args.output.resolve()),
        "--hidden-import", "comtypes.gen.UIAutomationClient",
        "--version-file", str(ROOT / "app" / "resources" / "version.txt"),
        "--icon", str(ROOT / "app" / "resources" / "app.ico"),
        str(ROOT / "main.py"),
    ]
    subprocess.run(command, cwd=ROOT, check=True)


if __name__ == "__main__":
    main()
