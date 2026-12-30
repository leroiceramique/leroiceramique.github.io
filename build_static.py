#!/usr/bin/env python3
"""P2: بناء مجلد dist للواجهة الثابتة بقائمة سماح صريحة.

يُستخدم في Cloudflare Pages (Build command: python3 build_static.py،
Output directory: dist) حتى لا يُنشر جذر المستودع كما هو — نشر الجذر
كان سيجعل bot.py والوثائق الداخلية ملفات ثابتة قابلة للتنزيل.
"""
import pathlib
import shutil
import sys

ROOT = pathlib.Path(__file__).resolve().parent
DIST = ROOT / "dist"

# فقط ما تحتاجه الواجهة في المتصفح. أي ملف جديد للواجهة يُضاف هنا عمداً.
ALLOWLIST = [
    "index.html",
    # pwa.html ليست هنا عمداً: هي نسخة الخادم على Render، ومدخل Cloudflare
    # هو الجذر فقط — _redirects يحوّل /pwa.html إلى / حتى لا تكون مدخلاً مضللاً.
    "sw.js",
    "version.json",
    "manifest.webmanifest",
    "icon.jpg",
    "app_version.json",
    "app_latest.apk",
    "_headers",
    "_redirects",
]


def main() -> int:
    if DIST.exists():
        shutil.rmtree(DIST)
    DIST.mkdir()
    missing = []
    for name in ALLOWLIST:
        src = ROOT / name
        if not src.is_file():
            missing.append(name)
            continue
        shutil.copy2(src, DIST / name)
    if missing:
        print("ملفات مفقودة من قائمة السماح: " + ", ".join(missing), file=sys.stderr)
        return 1
    total = sum(p.stat().st_size for p in DIST.iterdir())
    print(f"dist جاهز: {len(ALLOWLIST)} ملفاً، {total / 1048576:.1f}MB")
    for p in sorted(DIST.iterdir()):
        print("  " + p.name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
