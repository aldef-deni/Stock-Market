"""Buat paket deploy (zip) dari commit HEAD untuk diunggah ke hosting.

Isi zip = file yang ter-commit di git (persis versi HEAD), TANPA:
  - .env / rahasia, .venv, cache, log, laporan (memang tidak di-commit)
  - tests/ (tidak dibutuhkan di server)
  - CSV data/ yang Anda kelola di server (kecuali --with-data)
Ditambah DEPLOY_INFO.txt berisi commit, waktu build, dan langkah deploy.

Pemakaian:
    python scripts/make_deploy_zip.py                 # → ~/Downloads/aldef-deploy.zip
    python scripts/make_deploy_zip.py --out D:/x.zip
    python scripts/make_deploy_zip.py --with-data     # instalasi pertama: ikut template CSV data/
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXCLUDE_PREFIXES = ("tests/", "scripts/", "docs/")
EXCLUDE_FILES = {".gitattributes"}
# File data yang Anda isi/kelola sendiri di server: default TIDAK ikut agar tidak tertimpa.
USER_DATA = {"data/idx_emiten.csv", "data/idx_disclosures.csv", "data/ipo_idx.csv", "data/macro_id.csv"}


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True).stdout


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path.home() / "Downloads" / "aldef-deploy.zip"))
    ap.add_argument("--with-data", action="store_true",
                    help="ikutkan template CSV di data/ (hanya untuk instalasi pertama)")
    args = ap.parse_args()

    dirty = git("status", "--porcelain", "--untracked-files=no").decode().strip()
    if dirty:
        print("PERINGATAN: ada perubahan yang belum di-commit; zip hanya berisi versi HEAD:\n" + dirty)

    commit = git("rev-parse", "--short", "HEAD").decode().strip()
    subject = git("log", "-1", "--format=%s").decode().strip()
    author = git("log", "-1", "--format=%an <%ae>").decode().strip()
    files = [f for f in git("ls-tree", "-r", "--name-only", "HEAD").decode().splitlines()
             if not f.startswith(EXCLUDE_PREFIXES) and f not in EXCLUDE_FILES
             and (args.with_data or f not in USER_DATA)]

    built = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    info = f"""Aldef Market Reader — paket deploy
commit : {commit}  {subject}
author : {author}
dibuat : {built} (UTC)
file   : {len(files)}
data   : {"template CSV data/ IKUT (instalasi pertama)" if args.with_data else
          "template CSV data/ TIDAK ikut (isian Anda di server aman)"}

Langkah di hosting (Terminal cPanel / SSH), dari folder project:
  1. Ekstrak zip ini ke folder project (timpa file lama). File .env, data/portfolio.json,
     data/ohlcv/, logs/, reports/ di server TIDAK ikut tertimpa karena tidak ada di zip.
  2. source <virtualenv>/bin/activate
  3. pip install -e .
  4. aldef db upgrade && aldef db check
"""
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.writestr(f, git("show", f"HEAD:{f}"))
        z.writestr("DEPLOY_INFO.txt", info)
    tmp.replace(out)
    print(f"Paket deploy: {out}  ({out.stat().st_size / 1024:.0f} KB, {len(files)} file, commit {commit})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
