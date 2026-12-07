"""Build dist/SC2SS.exe: one file with Python and every library inside (no install needed).
Run it with build_exe.bat. Re-run whenever you change the code or want a newer yt-dlp
(SoundCloud changes sometimes break older versions):  build_exe.bat --update"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BUILD = ROOT / "build"
DIST = ROOT / "dist"

# What goes into the source zip (GPL: share it along with the exe). Never your login or music.
SOURCE_INCLUDE = ["sc2ss", "tests", "assets", "requirements.txt", "README.md", ".env.example",
                  "build_exe.py", "build_exe.bat", "sc2ss_launcher.py", "SC2SS.bat", "run.bat",
                  "sc2ss.sh", ".gitignore"]
SOURCE_SKIP_PARTS = {"__pycache__", ".pytest_cache"}


def pip(*args: str) -> None:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "--quiet", *args])


def make_icon(logo: Path | None) -> Path:
    sys.path.insert(0, str(ROOT))
    from sc2ss.gui import theme
    ico = BUILD / "sc2ss.ico"
    img = theme.app_icon(256)
    img.save(ico, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return ico


def find_logo() -> Path | None:
    for p in [ROOT / "assets" / "splash.png", ROOT / "assets" / "logo.png",
              *sorted(ROOT.glob("*splash*.png")), *sorted(ROOT.glob("*logo*.png"))]:
        if p.is_file():
            return p
    return None


def build_exe() -> Path:
    BUILD.mkdir(exist_ok=True)
    logo = find_logo()
    staged = BUILD / "assets"
    shutil.rmtree(staged, ignore_errors=True)
    staged.mkdir()
    if logo:
        shutil.copy2(logo, staged / "logo.png")
        print(f"logo: {logo.name}")
    ico = make_icon(logo)

    import PyInstaller.__main__
    args = [
        str(ROOT / "sc2ss_launcher.py"),
        "--name", "SC2SS", "--onefile", "--windowed", "--noconfirm", "--clean",
        "--icon", str(ico),
        "--add-data", f"{staged}{os.pathsep}assets",
        "--collect-data", "customtkinter",
        "--collect-submodules", "aioslsk",
        "--distpath", str(DIST), "--workpath", str(BUILD / "work"), "--specpath", str(BUILD),
    ]
    PyInstaller.__main__.run(args)
    return DIST / "SC2SS.exe"


def source_zip() -> Path:
    out = DIST / "SC2SS-source.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name in SOURCE_INCLUDE + [p.name for p in [find_logo()] if p]:
            path = ROOT / name
            files = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
            for f in files:
                rel = f.relative_to(ROOT)
                if SOURCE_SKIP_PARTS & set(rel.parts):
                    continue
                arc = f"SC2SS-source/{rel.as_posix()}"
                if f.suffix == ".sh":   # Linux/Chromebook script: Unix line endings, runnable
                    info = zipfile.ZipInfo(arc, date_time=time.localtime(f.stat().st_mtime)[:6])
                    info.external_attr = 0o100755 << 16
                    info.compress_type = zipfile.ZIP_DEFLATED
                    z.writestr(info, f.read_bytes().replace(b"\r\n", b"\n"))
                else:
                    z.write(f, arc)
    return out


if __name__ == "__main__":
    pip("pyinstaller")
    if "--update" in sys.argv:
        pip("--upgrade", "yt-dlp", "aioslsk")
    exe = build_exe()
    src = source_zip()
    print(f"\nBuilt: {exe}  ({exe.stat().st_size / 1_048_576:.0f} MB)")
    print(f"Source: {src}")
