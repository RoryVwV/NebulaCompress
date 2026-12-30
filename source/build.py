"""Rebuild on Windows with Python 3.12 x64. No hard-coded workstation paths."""
import os
from pathlib import Path, PureWindowsPath
import sys
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent


def prepare():
    # Keep one copy of FFmpeg in the release. Recover just its files for source builds.
    directory = ROOT / "ffmpeg"
    if all((directory / f).is_file() for f in ("ffmpeg.exe","ffprobe.exe")):
        return directory
    program = ROOT.parent / "NebulaCompress.exe"
    if not program.is_file():
        raise FileNotFoundError("Place FFmpeg, FFprobe and their DLLs in source/ffmpeg.")
    from PyInstaller.archive.readers import CArchiveReader
    reader = CArchiveReader(str(program))
    files = {}
    for entry in reader.toc:
        path = PureWindowsPath(entry)
        if path.parts[:-1] == ("ffmpeg",) and path.suffix.lower() in (".exe",".dll"):
            files[path.name] = entry
    if not {"ffmpeg.exe","ffprobe.exe"}.issubset(files):
        raise RuntimeError("The included FFmpeg tools were not found.")
    directory.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT) as temp:
        for name, entry in files.items():
            (Path(temp) / name).write_bytes(reader.extract(entry))
        for name in files:
            dest = directory / name
            if not dest.exists():
                (Path(temp) / name).rename(dest)
    return directory


def main():
    directory = prepare()
    print("FFmpeg:",directory)
    if "--prepare" in sys.argv:
        return
    if os.name != "nt":
        raise SystemExit("Build NebulaCompress.exe on Windows with Python x64.")
    cmd = [sys.executable, "-m", "PyInstaller", "--clean", "--noconfirm",
           "--onefile", "--windowed", "--noupx", "--name", "NebulaCompress",
           "--icon", str(ROOT / "assets" / "icon.ico"),
           "--collect-all", "tkinterdnd2", "--add-data", f"{ROOT / 'assets'};assets"]
    for path in sorted(directory.iterdir()):
        if path.is_file() and path.suffix.lower() in (".dll",".exe"):
            cmd += ["--add-binary", f"{path};ffmpeg"]
    cmd.append(str(ROOT / "main.py"))
    subprocess.run(cmd, cwd=ROOT, check=True)
    print("Built:",ROOT / "dist" / "NebulaCompress.exe")


if __name__ == "__main__":
    main()
