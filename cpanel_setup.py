"""Setup database untuk hosting TANPA Terminal (cPanel > Setup Python App > "Execute python script").

Isi kolom "Execute python script" dengan:  cpanel_setup.py
Script ini menjalankan `aldef db upgrade` lalu `aldef db check` dan menampilkan hasilnya.
Aman dijalankan berulang (migrasi hanya menerapkan yang belum ada).
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ.setdefault("ALDEF_HOME", HERE)


def run(args: list[str]) -> int:
    from aldef.cli import app

    print(f"\n$ aldef {' '.join(args)}", flush=True)
    try:
        # standalone_mode=False: Click MENGEMBALIKAN kode keluar (bukan melempar SystemExit)
        result = app(args, standalone_mode=False)
        return result if isinstance(result, int) else 0
    except SystemExit as exc:
        return int(exc.code or 0)
    except Exception as exc:  # tampilkan ringkas, jangan bocorkan rahasia
        print(f"GAGAL: {exc.__class__.__name__}: {str(exc).splitlines()[0]}", flush=True)
        return 1


if __name__ == "__main__":
    code = run(["db", "upgrade"])
    code = run(["db", "check"]) or code
    print("\nSELESAI" if code == 0 else "\nADA MASALAH — lihat pesan di atas", flush=True)
    sys.exit(code)
