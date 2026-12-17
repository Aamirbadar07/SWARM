"""Build an offline Windows demo for this PC without personal state."""

import os
import subprocess
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

root = Path(__file__).resolve().parents[1]
os.chdir(root)
files = set(
    map(Path, subprocess.check_output(["git", "ls-files"], text=True).splitlines())
)
files.update([Path(".runtime/pyvenv.cfg"), Path(".runtime/Scripts/python.exe")])
for folder in ["frontend/out", ".runtime/Lib/site-packages"]:
    for f in Path(folder).rglob("*"):
        if (
            "__pycache__" in f.parts
            or f.suffix == ".pyc"
            or f.name in {"direct_url.json", "uv_cache.json"}
        ):
            continue
        if folder.startswith(".runtime") and f.parts[3].startswith(
            ("ruff", "playwright")
        ):
            continue
        if f.is_file():
            files.add(f)
assert Path("frontend/out/index.html") in files
assert Path("desktop.py") in files
dest = root.parent / "SWARM-Windows.zip"
with ZipFile(dest, "w", compression=ZIP_DEFLATED, compresslevel=5) as z:
    for f in sorted(files):
        if (
            f.name == ".env"
            or f.suffix in (".log", ".db")
            or (f.suffix == ".pem" and f.name != "cacert.pem")
            or f.is_symlink()
            or not f.resolve().is_relative_to(root)
        ):
            raise ValueError(f)
        if f.name == "Start-SWARM.cmd":
            data = f.read_text().replace(
                "@echo off",
                "@echo off\nset PORT=8770\nset SWARM_MODE=auto\nset SWARM_ALLOW_OPENROUTER=yes\nset SWARM_ALLOW_MODEL=no\nset SWARM_ALLOW_NVIDIA=no",
            )
            z.writestr(f.as_posix(), data.replace("\n", "\r\n"))
        else:
            z.write(f, f.as_posix())
    z.writestr(
        "READ-FIRST.txt",
        "Extract All to a fresh folder. Double-click Start-SWARM.cmd. Keep that window open. The app opens at http://127.0.0.1:8770. This build uses Python 3.14 at C:/Python314 on this PC. OpenRouter Free uses your existing environment key when available. Use fictional orders. No previous order history or keys are bundled. The included README describes the source checkout on port 8765. The demo does not need npm, Docker or development tools. Playwright and Ruff are development dependencies excluded from this archive.",
    )
print(dest.stat().st_size, len(files), max(len(str(x)) for x in files))
