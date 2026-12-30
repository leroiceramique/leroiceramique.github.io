#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""رفع/فحص ختم الإصدار في كل مواضعه دفعة واحدة (P0).

المواضع الملزمة:
  bot.py       PWA_VERSION
  index.html   CERAM_STAMP + APP_VER
  sw.js        ceram-pwa-gp-v<N>
  version.json stamp
  pwa.html     العنصر __PWA_VER__ (يُستبدل وقت الخدمة من الخادم)

الاستعمال:
  python3 bump_stamp.py --check
  python3 bump_stamp.py                 # رفع +1
  python3 bump_stamp.py --to 140 --note "وصف قصير للإصدار" \
      --changelog-note "وصف أطول يُفتتح به CHANGELOG.md"

خريطة الإصدار: رقم إصدار CHANGELOG = الختم + 123 (يفرضها test_engineering).
"""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CHANGELOG_OFFSET = 123

PATTERNS = [
    ("bot.py", "PWA_VERSION", re.compile(r'(PWA_VERSION\s*=\s*")(\d+)(")')),
    ("index.html", "CERAM_STAMP", re.compile(r'(CERAM_STAMP\s*=\s*")(\d+)(")')),
    ("index.html", "APP_VER", re.compile(r'(APP_VER\s*=\s*")(\d+)(")')),
    ("sw.js", "cache", re.compile(r"(ceram-pwa-gp-v)(\d+)()")),
]


def read_stamps():
    stamps = {}
    for fname, label, pat in PATTERNS:
        text = (ROOT / fname).read_text(encoding="utf-8")
        hits = pat.findall(text)
        if len(hits) != 1:
            raise SystemExit(f"❌ {fname}:{label} — وُجد {len(hits)} موضعاً، المتوقع 1")
        stamps[f"{fname}:{label}"] = int(hits[0][1])
    version = json.loads((ROOT / "version.json").read_text(encoding="utf-8"))
    stamps["version.json:stamp"] = int(version["stamp"])
    pwa = (ROOT / "pwa.html").read_text(encoding="utf-8")
    if "__PWA_VER__" not in pwa:
        raise SystemExit("❌ pwa.html بلا عنصر __PWA_VER__")
    return stamps


def check(stamps):
    values = set(stamps.values())
    for name, value in stamps.items():
        print(f"  {name} = {value}")
    if len(values) != 1:
        print("❌ الأختام غير متطابقة — شغّل: python3 bump_stamp.py --to <الأحدث>")
        return None
    stamp = values.pop()
    print(f"✅ الأختام متطابقة: {stamp}")
    return stamp


def apply_stamp(new_stamp, note, changelog_note):
    for fname, label, pat in PATTERNS:
        path = ROOT / fname
        text = path.read_text(encoding="utf-8")
        text, n = pat.subn(lambda m: m.group(1) + str(new_stamp) + m.group(3), text, count=1)
        if n != 1:
            raise SystemExit(f"❌ تعذّر تحديث {fname}:{label}")
        path.write_text(text, encoding="utf-8")
    vpath = ROOT / "version.json"
    version = json.loads(vpath.read_text(encoding="utf-8"))
    version["stamp"] = str(new_stamp)
    if note:
        version["note"] = f"ختم {new_stamp} — {note}"
    vpath.write_text(json.dumps(version, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if changelog_note:
        cpath = ROOT / "CHANGELOG.md"
        old = cpath.read_text(encoding="utf-8")
        entry = f"## v{new_stamp + CHANGELOG_OFFSET} — «{changelog_note} (ختم {new_stamp})»\n\n---\n\n"
        if old.startswith(f"## v{new_stamp + CHANGELOG_OFFSET} "):
            print("ℹ️ إدخال CHANGELOG لهذا الإصدار موجود أصلاً — لم يُكرر")
        else:
            cpath.write_text(entry + old, encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true", help="فحص التطابق فقط دون تعديل")
    ap.add_argument("--to", type=int, help="الختم الهدف (الافتراضي: الحالي + 1)")
    ap.add_argument("--note", default="", help="وصف قصير يُكتب في version.json")
    ap.add_argument("--changelog-note", default="", help="عنوان إدخال CHANGELOG.md الجديد")
    args = ap.parse_args()

    stamps = read_stamps()
    current = check(stamps)
    if args.check:
        sys.exit(0 if current is not None else 1)
    target = args.to if args.to is not None else max(stamps.values()) + 1
    if current == target:
        print(f"ℹ️ الختم أصلاً {target} في كل المواضع — لا تعديل")
        return
    apply_stamp(target, args.note, args.changelog_note)
    print(f"⬆️ رُفع الختم إلى {target}:")
    if check(read_stamps()) != target:
        sys.exit(1)


if __name__ == "__main__":
    main()
