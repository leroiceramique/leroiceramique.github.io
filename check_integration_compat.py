#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""فحص التوافق الآلي قبل النشر — عقد التكامل INTEGRATION_API.md.

يتحقق أن الثابت INTEGRATION_API_VERSION في الكود المصدري مطابق لإصدار
العقد المعلن في INTEGRATION_API.md (السطر المفعوم: API_CONTRACT_VERSION: N).
أي اختلاف يفشل الفحص (exit 1) — يُشغَّل في CI لكلا المستودعين.

التشغيل: python3 tools/check_integration_compat.py [جذر-المستودع]
"""
import os
import re
import sys

CONTRACT_RE = re.compile(r"^API_CONTRACT_VERSION:\s*(\d+)\s*$", re.M)
CODE_RE = re.compile(r'INTEGRATION_API_VERSION\s*=\s*"(\d+)"')
CODE_FILES = ("control_panel.py", "bot.py")


def fail(msg):
    print("❌ فحص التوافق فشل —", msg)
    sys.exit(1)


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    root = os.path.abspath(root)
    doc = os.path.join(root, "INTEGRATION_API.md")
    if not os.path.exists(doc):
        fail("INTEGRATION_API.md غير موجود في " + root)
    m = CONTRACT_RE.search(open(doc, encoding="utf-8").read())
    if not m:
        fail("سطر إصدار العقد (API_CONTRACT_VERSION:) غير موجود في INTEGRATION_API.md")
    doc_ver = m.group(1)
    found = {}
    for name in CODE_FILES:
        p = os.path.join(root, name)
        if not os.path.exists(p):
            continue
        mm = CODE_RE.search(open(p, encoding="utf-8", errors="replace").read())
        if not mm:
            fail(name + " بلا ثابت INTEGRATION_API_VERSION — الطرف غير مكتمل للعقد")
        found[name] = mm.group(1)
    if not found:
        fail("لا control_panel.py ولا bot.py في " + root)
    for name, ver in found.items():
        if ver != doc_ver:
            print(f"العقد في INTEGRATION_API.md = {doc_ver} — {name} = {ver}")
            fail("إصدار العقد في " + name + " لا يطابق INTEGRATION_API.md — راجع العقد أو الكود قبل النشر")
    print("✅ توافق التكامل: العقد v" + doc_ver + " = " +
          " و ".join(f"{k} v{v}" for k, v in found.items()))
    sys.exit(0)


if __name__ == "__main__":
    main()
