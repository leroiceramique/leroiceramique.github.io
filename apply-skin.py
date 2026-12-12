#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-skin.py — أداة تطبيق الهويات على أساس ختم جديد، بفصل صارم بين النسختين.

الاستخدام:
    python3 apply-skin.py --base pwa.html --brand leroi   --out pwa-leroi.html
    python3 apply-skin.py --base pwa.html --brand produit --out pwa-produit.html

القاعدة الذهبية: لا تُطبَّق هويتان على ملف واحد أبداً، ولا تُنسخ ملفات جاهزة
بين النسختين. التحديث الوظيفي (ختم جديد) يُبنى على «الأصل الخالي» ثم تأخذ كل
نسخة هويتها من هنا — فتبقى النسختان مستقلتين تماماً.
يتطلب مجلد الهويات: design-system-leroi.css و design-system-produit.css."""
import argparse
import re
import sys

LEROI_CSS = "design-system-leroi.css"
PRODUIT_CSS = "design-system-produit.css"
FONT_LINKS = ('<link rel="preconnect" href="https://fonts.googleapis.com">\n'
              '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>\n'
              '<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans+Arabic:wght@400;500;600;700&display=swap" rel="stylesheet">\n')
NEUTRAL_LOGO = ("<img src=\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='160' height='160'%3E"
                "%3Crect width='160' height='160' rx='34' fill='%230F766E'/%3E"
                "%3Crect x='30' y='54' width='42' height='30' rx='6' fill='%23FFFFFF' opacity='.92'/%3E"
                "%3Crect x='80' y='40' width='46' height='30' rx='6' fill='%23FFFFFF' opacity='.72'/%3E"
                "%3Crect x='46' y='94' width='68' height='30' rx='6' fill='%23A9D9D1'/%3E%3C/svg%3E\"")

# تحييد Produit: نصوص العلامة + ألوان السبلاش الثابتة (HTML فقط — لا JS)
PRODUIT_TEXT = [
    ("/* v120: تدرج الهيدر — ختم 102: هوية Le Roi (كحلي ملكي/ذهبي) */", "/* v120: تدرج الهيدر */"),
    ("/* ─── شاشة الدخول — ورق LE ROI ─── */", "/* ─── شاشة الدخول ─── */"),
    ("   هوية LE ROI DE LA CÉRAMIQUE بنسخة معاصرة: زجاج، عمق، حركة، نعومة",
     "   طبقة بصرية معاصرة: زجاج، عمق، حركة، نعومة"),
    ("     v211: ألوان ثابتة بهوية ورق LE ROI (كريمي/ذهبي) لا تتبع متغيرات الثيم — الوضع الليلي",
     "     v211: ألوان ثابتة محايدة لا تتبع متغيرات الثيم — الوضع الليلي"),
    ('<div class="wm">LE ROI · DE LA CÉRAMIQUE</div>',
     '<div class="wm">CERAMSTOCK · INVENTORY SYSTEM</div>'),
]
PRODUIT_SPLASH = [
    ("background:#f4f1ea", "background:#eef2f4"),
    ("background:#fffdf8;border:1px solid #eadfc8;box-shadow:0 14px 44px rgba(60,45,10,.14)",
     "background:#ffffff;border:1px solid #d7e1e6;box-shadow:0 14px 44px rgba(23,32,42,.14)"),
    ("border:3px solid #d8b23e;box-shadow:0 10px 30px rgba(28,46,74,.35),0 0 0 6px rgba(201,162,39,.15)",
     "border:3px solid #0f766e;box-shadow:0 10px 30px rgba(15,118,110,.25),0 0 0 6px rgba(15,157,143,.12)"),
    ('style="font-size:17px;font-weight:900;color:#231a08"',
     'style="font-size:17px;font-weight:900;color:#17202a"'),
    ('style="font-size:11px;font-weight:800;letter-spacing:2px;color:#a8871f">LE ROI · DE LA CÉRAMIQUE</div>',
     'style="font-size:11px;font-weight:800;letter-spacing:2px;color:#0f766e">CERAMSTOCK · INVENTORY SYSTEM</div>'),
    ("border:3px solid rgba(160,130,60,.25);border-top-color:#c99a2e",
     "border:3px solid rgba(15,118,110,.22);border-top-color:#0f766e"),
    ('style="font-size:13.5px;font-weight:700;color:#8a7a5c;',
     'style="font-size:13.5px;font-weight:700;color:#5f6b76;'),
    ("background:linear-gradient(135deg,#e0b64c,#c99a2e)", "background:#0f766e"),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--brand", choices=["leroi", "produit"], required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    s = open(args.base, encoding="utf-8").read()
    base_js = re.findall(r"<script[^>]*>([\s\S]*?)</script>", s)

    if args.brand == "produit":
        for old, new in PRODUIT_TEXT:
            assert old in s, "مرساة نصية مفقودة (تحقق من نسخة الأساس): " + old[:60]
            s = s.replace(old, new, 1)
        a = s.index('<div id="bootSplash"')
        b = s.index('<style>@keyframes bspin', a)
        splash = s[a:b]
        for old, new in PRODUIT_SPLASH:
            assert old in splash, "مرساة سبلاش مفقودة: " + old[:60]
            splash = splash.replace(old, new, 1)
        splash, n = re.subn(r'<img src="data:image/jpeg;base64,[A-Za-z0-9+/=]+"', NEUTRAL_LOGO, splash, count=1)
        assert n == 1, "شعار السبلاش لم يُستبدل"
        s = s[:a] + splash + s[b:]
        # APP_ICON_URI — التسريب الملكي الأهم (v112-b): ثابت JS يحمل تاج Le Roi base64
        # ويُستبدل وقت التشغيل في شعار الهيدر وشاشة الدخول وأيقونة التبويب والإشعارات.
        # استثناء جراحي موثق: «أصل عرض» فقط، ويُثبت أدناه أنه تعديل JS الوحيد.
        icon_pat = r'const APP_ICON_URI = "data:image/jpeg;base64,[A-Za-z0-9+/=]+"'
        globals()["_ICON_PAT"] = icon_pat
        globals()["_ICON_NEW"] = ('const APP_ICON_URI = "data:image/svg+xml,%3Csvg xmlns=\'http://www.w3.org/2000/svg\' '
                                  "width='160' height='160'%3E%3Crect width='160' height='160' rx='34' fill='%230F766E'/%3E"
                                  "%3Crect x='30' y='54' width='42' height='30' rx='6' fill='%23FFFFFF' opacity='.92'/%3E"
                                  "%3Crect x='80' y='40' width='46' height='30' rx='6' fill='%23FFFFFF' opacity='.72'/%3E"
                                  "%3Crect x='46' y='94' width='68' height='30' rx='6' fill='%23A9D9D1'/%3E%3C/svg%3E\"")
        assert len(re.findall(icon_pat, s)) == 1, "APP_ICON_URI غير موجود بموضع واحد"
        s = re.sub(icon_pat, globals()["_ICON_NEW"], s, count=1)
        meta = '<meta name="theme-color" content="#1E293B">'
        skin_id, css_file, skin_label = "cs-skin-v112", PRODUIT_CSS, "اللون المحايد Produit"
    else:
        meta = '<meta name="theme-color" content="#101C2C">'
        skin_id, css_file, skin_label = "lr-skin-v112", LEROI_CSS, "هوية Le Roi Ceramique"

    old_meta = '<meta name="theme-color" content="#5865f2">'
    assert old_meta in s, "مرساة theme-color غير موجودة"
    s = s.replace(old_meta, meta, 1)
    s = s.replace(meta, meta + "\n" + FONT_LINKS, 1)
    css = open(css_file, encoding="utf-8").read()
    skin = ('\n<!-- ═══ طبقة ' + skin_label + ' — تجاوز CSS فقط، صفر منطق ═══ -->\n'
            '<style id="' + skin_id + '">\n' + css + '\n</style>\n')
    assert "</body>" in s
    s = s.replace("</body>", skin + "</body>", 1)

    out_js = re.findall(r"<script[^>]*>([\s\S]*?)</script>", s)
    if args.brand == "produit":
        # إثبات الجراحة: JS الناتج == JS الأساس مع استبدال APP_ICON_URI فقط
        expected_js = [re.sub(globals()["_ICON_PAT"], globals()["_ICON_NEW"], j, count=1) for j in base_js]
        assert out_js == expected_js, "تغيّر JS خارج استثناء APP_ICON_URI — ممنوع!"
    else:
        assert base_js == out_js, "كتل JS تغيّرت — ممنوع!"
    if args.brand == "produit":
        brands = [m for m in ["LE ROI", "Le Roi", "leroiceramique"] if m in s]
        assert not brands, "بقايا علامة: " + str(brands)
    open(args.out, "w", encoding="utf-8").write(s)
    print("✅", args.brand, "→", args.out, "— JS مطابق بايت ببايت، الهوية:", skin_label)


if __name__ == "__main__":
    main()
