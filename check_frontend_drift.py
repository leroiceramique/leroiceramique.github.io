#!/usr/bin/env python3
"""P3: قياس انجراف الواجهتين — index.html (التطبيق أولاً) وpwa.html (الويب).

الدوال المشتركة بالاسم نفسه يجب أن تتطابق حرفياً بعد تطبيع الفراغات،
وإلا فهي «منجرفة»: إصلاح وصل لواجهة ولم يصل للأخرى. السقّاطة (ratchet):
الانجراف مسموح له أن ينقص فقط — أي زيادة عن خط الأساس تُفشل الفحص.
خط الأساس يُخفَّض يدوياً عند كل تقليص حقيقي، ولا يُرفع أبداً لتبرير انجراف جديد.

الاستعمال:
    python3 check_frontend_drift.py           # تقرير
    python3 check_frontend_drift.py --check   # فشل عند تجاوز خط الأساس
    python3 check_frontend_drift.py --list    # أسماء الدوال المنجرفة
"""
import hashlib
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent

# خط أساس 2026-12-30 (ختم 141): 309 دوال مشتركة، 235 متطابقة، 74 منجرفة.
BASELINE_DRIFTED = 74
BASELINE_ONLY_PWA = 3


def extract_functions(text):
    """اسم الدالة -> بصمات أجسادها (تطبيع الفراغات فقط)."""
    out = {}
    for m in re.finditer(r"(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(", text):
        i = text.find("{", m.end())
        if i < 0:
            continue
        depth, j = 0, i
        while j < len(text):
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        body = re.sub(r"\s+", " ", text[m.start():j + 1]).strip()
        out.setdefault(m.group(1), []).append(
            hashlib.sha256(body.encode("utf-8")).hexdigest()[:12])
    return out


def drift_report(index_text, pwa_text):
    fi = extract_functions(index_text)
    fp = extract_functions(pwa_text)
    common = set(fi) & set(fp)
    drifted = sorted(n for n in common if fi[n] != fp[n])
    return {
        "index_functions": len(fi),
        "pwa_functions": len(fp),
        "common": len(common),
        "identical": len(common) - len(drifted),
        "drifted": drifted,
        "only_index": sorted(set(fi) - set(fp)),
        "only_pwa": sorted(set(fp) - set(fi)),
    }


def main(argv):
    index = (ROOT / "index.html").read_text(encoding="utf-8", errors="ignore")
    pwa = (ROOT / "pwa.html").read_text(encoding="utf-8", errors="ignore")
    r = drift_report(index, pwa)
    print(f"دوال التطبيق index: {r['index_functions']} — الويب pwa: {r['pwa_functions']}")
    print(f"مشتركة: {r['common']} — متطابقة: {r['identical']} — منجرفة: {len(r['drifted'])}"
          f" (خط الأساس {BASELINE_DRIFTED})")
    print(f"خاصة بالتطبيق: {len(r['only_index'])} — خاصة بالويب: {len(r['only_pwa'])}"
          f" (خط الأساس {BASELINE_ONLY_PWA})")
    if "--list" in argv:
        print("المنجرفة: " + ", ".join(r["drifted"]))
        print("خاصة بالويب: " + ", ".join(r["only_pwa"]))
    if "--check" in argv:
        bad = []
        if len(r["drifted"]) > BASELINE_DRIFTED:
            bad.append(f"الانجراف زاد: {len(r['drifted'])} > {BASELINE_DRIFTED} — "
                       "طبّق تعديلك على الواجهتين (التطبيق أولاً ثم الويب)")
        if len(r["only_pwa"]) > BASELINE_ONLY_PWA:
            bad.append(f"دوال خاصة بالويب زادت: {len(r['only_pwa'])} > {BASELINE_ONLY_PWA} — "
                       "لا ميزة في pwa بلا نظير في index")
        if bad:
            print("\n".join("❌ " + b for b in bad), file=sys.stderr)
            return 1
        print("✅ الانجراف ضمن خط الأساس")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
