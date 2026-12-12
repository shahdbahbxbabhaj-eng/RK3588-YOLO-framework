"""Refresh LICENSE-AGPL with the verbatim GNU AGPL-3.0 text.

Run from a machine with internet access:

    python scripts/fetch_license.py

The scope header at the top of the file is preserved; everything after it is
replaced with the text downloaded from gnu.org.
"""
from __future__ import annotations

import sys
import urllib.request
from pathlib import Path

URL = "https://www.gnu.org/licenses/agpl-3.0.txt"
ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "LICENSE-AGPL"
MARKER = "The full, verbatim license text follows. Refresh it with `make license`."


def main() -> int:
    try:
        req = urllib.request.Request(URL, headers={"User-Agent": "rkaim-license-bootstrap/1.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8")
    except Exception as exc:
        print(f"[license] download failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        print(f"[license] fetch {URL} by hand and paste it under the header in {TARGET}")
        return 1
    if "END OF TERMS AND CONDITIONS" not in body:
        print("[license] downloaded text does not look like AGPL-3.0", file=sys.stderr)
        return 1
    header = ""
    if TARGET.exists():
        old = TARGET.read_text(encoding="utf-8")
        if MARKER in old:
            header = old.split(MARKER)[0] + MARKER + "\n\n" + "-" * 80 + "\n\n"
    TARGET.write_text(header + body, encoding="utf-8")
    print(f"[license] wrote {TARGET} ({TARGET.stat().st_size} B)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
