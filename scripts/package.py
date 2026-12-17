"""Build SWARM-Professional.zip: tracked source plus the prebuilt UI.

The archive contains no virtual environment, database, .env, logs or git
history. SETUP-SWARM.cmd creates the environment on the target PC, and the
prebuilt frontend/out means Node.js is not needed to run it.

  .runtime\\Scripts\\python.exe scripts\\package.py [output.zip]
"""

import re
import subprocess
import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
# Shapes of real provider keys. A match anywhere aborts the build.
SECRET = re.compile(
    rb"sk-or-v1-[0-9a-f]{20,}|AIza[0-9A-Za-z_\-]{30,}|nvapi-[0-9A-Za-z_\-]{20,}"
)
FORBIDDEN = re.compile(
    r"(^|/)(\.env|.*\.db.*|.*\.log|\.runtime|node_modules|\.git)(/|$)"
)


def files():
    tracked = (
        subprocess.run(
            ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
        )
        .stdout.decode()
        .split("\0")
    )
    out = [ROOT / "frontend/out"]
    if not (out[0] / "index.html").is_file():
        sys.exit("Build the frontend first: npm --prefix frontend run build")
    built = [p for p in out[0].rglob("*") if p.is_file()]
    return sorted({ROOT / t for t in tracked if t} | set(built))


def main():
    dest = (
        Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dist/SWARM-Professional.zip"
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    chosen = files()
    for f in chosen:  # validate everything before writing anything
        rel = f.relative_to(ROOT).as_posix()
        if FORBIDDEN.search(rel) or f.is_symlink():
            raise SystemExit(f"Refusing to package {rel}")
        if SECRET.search(f.read_bytes()):
            raise SystemExit(f"Possible credential in {rel}; no archive written")
    with ZipFile(dest, "w", ZIP_DEFLATED, compresslevel=9) as z:
        for f in chosen:
            z.write(f, "SWARM/" + f.relative_to(ROOT).as_posix())
    print(f"{dest}  {dest.stat().st_size / 1e6:.2f} MB  {len(chosen)} files")


if __name__ == "__main__":
    main()
