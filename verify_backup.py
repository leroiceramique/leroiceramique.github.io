#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""فحص سلامة ملف نسخة احتياطية (backup_*.json) دون طباعة أي بيانات.

الاستعمال: python3 verify_backup.py <backup_YYYY-MM-DD_HH-MM.json>

يتحقق أن الملف JSON صالح، وأن الجداول الأساسية موجودة كقوائم،
ويطبع الأعداد والبصمة SHA-256 فقط — لا أسماء ولا صفوف.
رمز الخروج 1 عند أي خلل بنيوي أو قائمة أساسية فارغة.
"""
import hashlib
import json
import sys
from pathlib import Path

REQUIRED_LISTS = ["products", "transactions", "users", "invoices", "invoice_items"]
MUST_BE_NONEMPTY = ["products", "users"]


def main():
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    path = Path(sys.argv[1])
    raw = path.read_bytes()
    print(f"الملف: {path.name} — {len(raw)} بايت")
    print(f"SHA-256: {hashlib.sha256(raw).hexdigest()}")
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        print(f"❌ ليس JSON صالحاً: {exc}")
        return 1
    if not isinstance(data, dict):
        print("❌ الجذر ليس كائناً — ليست نسخة مصدّرة من البوت")
        return 1
    ok = True
    for key in REQUIRED_LISTS:
        value = data.get(key)
        if not isinstance(value, list):
            print(f"❌ {key}: مفقودة أو ليست قائمة")
            ok = False
            continue
        print(f"  {key}: {len(value)} صفاً")
        if key in MUST_BE_NONEMPTY and not value:
            print(f"❌ {key} فارغة — نسخة مشبوهة، لا تستعد منها")
            ok = False
    extra = sorted(k for k, v in data.items() if isinstance(v, list) and k not in REQUIRED_LISTS)
    if extra:
        print("  قوائم إضافية: " + ", ".join(f"{k}={len(data[k])}" for k in extra))
    print("✅ بنية النسخة سليمة" if ok else "❌ النسخة غير صالحة للاستعادة")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
