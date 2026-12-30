#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""فحص تركيب كل كتل <script> المضمّنة في index.html وpwa.html عبر node --check.

الاستعمال: python3 check_inline_js.py [ملف.html ...]
يتخطى الكتل ذات src أو النوع غير الجافاسكربتي (JSON وغيره).
"""
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_RE = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.S | re.I)
JS_TYPES = {"", "text/javascript", "application/javascript", "module"}


def check_file(path):
    html = Path(path).read_text(encoding="utf-8", errors="replace")
    blocks = []
    for attrs, body in SCRIPT_RE.findall(html):
        if re.search(r"\bsrc\s*=", attrs, re.I):
            continue
        m = re.search(r'type\s*=\s*["\']([^"\']*)["\']', attrs, re.I)
        if m and m.group(1).strip().lower() not in JS_TYPES:
            continue
        if body.strip():
            blocks.append(body)
    failures = 0
    for i, body in enumerate(blocks, 1):
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(body)
            tmp = fh.name
        result = subprocess.run(["node", "--check", tmp], capture_output=True, text=True)
        Path(tmp).unlink(missing_ok=True)
        if result.returncode != 0:
            failures += 1
            print(f"❌ {path} كتلة #{i}:\n{result.stderr.strip()[:500]}")
    print(f"{'✅' if not failures else '❌'} {path}: {len(blocks)} كتلة، {failures} فاشلة")
    return failures


def main():
    files = sys.argv[1:] or ["index.html", "pwa.html"]
    sys.exit(1 if sum(check_file(f) for f in files) else 0)


if __name__ == "__main__":
    main()
