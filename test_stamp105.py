#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""بطارية اختبار ختم 105 — الاختبارات الثمانية المطلوبة في برومبت المالك
+ فحوصات واجهة التسجيل المستعادة. تُشغَّل محلياً بلا قاعدة بيانات."""
import os
import re
import sys

os.environ.setdefault("BOT_TOKEN", "123456:AAEdummy_token_for_tests_only_1234567890")
os.environ.setdefault("ADMIN_IDS", "123456789")
os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost:5432/tests_dummy")
os.environ.pop("RENDER_EXTERNAL_URL", None)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bot  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, note=""):
    (PASS if cond else FAIL).append(name + ((" — " + note) if note and not cond else ""))
    print(("✅ " if cond else "❌ ") + name + ((" | " + note) if note else ""))


# ═══ الاختبار 1: 120/60 تُسجل بالقطعة أو عبر Palette بمعامل السلعة نفسها ═══
check("T1a: وحدة 120/60 بالقطعة (فئة مخزنة)",
      bot._get_unit_ar("roma blanc", "12060") == "قطعة")
check("T1b: 120/60 داخل نظام Palette",
      not bot._is_pal_excluded_cat("12060"))
check("T1c: تحويل Palette بمعامل السلعة — 4 Palette × 70 = 280 قطعة",
      bot._pwa_palette_calc(70, 4) == (280, None),
      note=str(bot._pwa_palette_calc(70, 4)))
check("T1d: المعامل لكل سلعة على حدة — 4 Palette × 36 = 144",
      bot._pwa_palette_calc(36, 4) == (144, None))
check("T1e: الخادم يرفض معاملاً قادماً من العميل — الحساب من القاعدة فقط",
      bot._pwa_palette_calc(70, 0)[0] is None)

# ═══ الاختبار 2: سلع parquet بالعلبة وPalette متاح ═══
check("T2a: وحدة parquet بالعلبة", bot._get_unit_ar("anything", "parquet") == "علبة")
check("T2b: parquet داخل نظام Palette", not bot._is_pal_excluded_cat("parquet"))

# ═══ الاختبار 3: سلع pierre بالعلبة وPalette متاح ═══
check("T3a: وحدة pierre بالعلبة", bot._get_unit_ar("anything", "pierre") == "علبة")
check("T3b: pierre داخل نظام Palette", not bot._is_pal_excluded_cat("pierre"))

# ═══ الاختبار 4: motif وplante لا يقبلان Palette إطلاقاً ═══
check("T4a: motif خارج Palette بالفئة المخزنة", bot._is_pal_excluded_cat("motif"))
check("T4b: plante خارج Palette بالفئة المخزنة", bot._is_pal_excluded_cat("plante"))
check("T4c: motif خارج Palette بالاسم (سلع قديمة)", bot._is_pal_excluded_name("motif decor beige"))

# ═══ الاختبار 5: باقي السلع لا يُنقل إلى parquet/pierre بسبب كلمات الاسم ═══
# الفئة المخزنة تتقدم على الاسم دائماً — والاستنتاج من الاسم للقراءة فقط.
check("T5a: سلعة باقي السلع باسمها يحتوي parquet تبقى في باقي السلع",
      bot._product_category({"name": "ديكور parquet جدران", "category": "other"}) == "other")
check("T5b: سلعة قديمة بلا فئة مخزنة بادئة parquet تُقرأ من الاسم للعرض فقط",
      bot._product_category({"name": "parquet oak 20/75", "category": ""}) == "parquet",
      note="قراءة عرض فقط — لا كتابة في القاعدة")
check("T5c: كلمة pierre في الاسم لا تعني فئة pierre حين الفئة مخزنة other",
      bot._product_category({"name": "حجر pierre أبيض", "category": "other"}) == "other")
# لا يوجد أي كود يكتب الفئة تلقائياً عند القراءة/الإنشاء/الحركات
botsrc = open(os.path.join(HERE, "bot.py"), encoding="utf-8").read()
setcat_i = botsrc.find("def _pwa_api_product_set_category")
setcat_body = botsrc[setcat_i:botsrc.find("def _pwa_api_product_purge", setcat_i)]
check("T5d: كاتب حقل الفئة الوحيد في الخادم هو set_category (حقل الفئة فقط)",
      botsrc.count("UPDATE products SET category") == 1
      and "UPDATE products SET category = %s " in setcat_body
      and "WHERE id = %s AND NOT archived " in setcat_body
      and "SET category" not in botsrc.replace("UPDATE products SET category = %s ", "", 1).split("def _pwa_api_product_set_category")[0].replace("SET category_sizes", "").replace("SET cat", ""),
      note="كاتب واحد حصراً")
check("T5e: الإنشاء يخزن الفئة الصريحة ولا يستنتجها من الاسم",
      "cat = _norm_product_category(category)" in botsrc
      and "pal_v, cat))" in botsrc)

# ═══ الاختبار 6: لا يتحرك أي شيء تلقائياً — النقل بقرار المستخدم حصراً ═══
idx = open(os.path.join(HERE, "index.html"), encoding="utf-8").read()
check("T6a: نداء set_category في الواجهة من زر التأكيد فقط",
      idx.count("/api/products/set_category") == 1
      and "dlgMoveCatGo" in idx)
check("T6b: لا نداء تلقائي عند التحميل أو القوائم",
      "onload" not in idx[idx.find("/api/products/set_category") - 400:idx.find("/api/products/set_category")])
check("T6c: الخادم يرفض غير المدراء ويطلب فئة صالحة",
      'if not _pwa_perm_map(user)["admin"]' in botsrc
      and 'return False, None, ("الفئة غير معروفة' in botsrc)

# ═══ الاختبار 7: النقل لا يغير الكمية ولا المعامل ولا أي بيانات أخرى ═══
check("T7a: عبارة SQL تحدّث حقل الفئة فقط (لا اسم ولا كمية ولا معامل في SET)",
      re.search(r'UPDATE products SET category = %s\s*"\s*"WHERE id = %s AND NOT archived\s*"\s*"RETURNING',
                botsrc) is not None,
      note="SET category وحده بين UPDATE وWHERE وRETURNING")
check("T7b: لا INSERT ولا DELETE في مسار النقل",
      "INSERT" not in botsrc[bot.__dict__.get("_x", 0) or botsrc.find("def _pwa_api_product_set_category"):
                                botsrc.find("def _pwa_api_product_purge")]
      and "DELETE" not in botsrc[botsrc.find("def _pwa_api_product_set_category"):
                                 botsrc.find("def _pwa_api_product_purge")])
check("T7c: المعامل palette_boxes يعود كما هو بعد النقل (RETURNING)",
      "RETURNING name, quantity, category, palette_boxes" in botsrc)

# ═══ الاختبار 8: السلعة لا تظهر في فئتين ═══
check("T8a: الفئة قيمة واحدة (عمود واحد لا قائمة)",
      "category VARCHAR(20) NOT NULL DEFAULT ''" in botsrc)
check("T8b: الفلتر يصنّف كل صف بفئة واحدة (typeOfRow)",
      "function typeOfRow(p)" in idx and "typeOfRow(p) === S.invType" in idx)

# ═══ فحوصات واجهة التسجيل المستعادة ═══
for token, label in [
    ('id="wizS1"', "خطوة اختيار الفئة"),
    ('id="wizS2"', "خطوة الاسم والكمية"),
    ('id="wizSizeBtn"', "منتقي القياس 📏"),
    ('id="wizFacBtn"', "منتقي المصنع 🏭"),
    ('id="wizFacView"', "قائمة المصانع"),
    ('id="wizSizeView"', "قائمة القياسات"),
    ('id="nPalFld"', "حقل معامل Palette"),
    ('id="dlgMoveCat"', "نافذة تغيير الفئة"),
    ('data-t="pierre"', "فئة pierre"),
    ('data-t="parquet"', "فئة parquet"),
]:
    check("واجهة: " + label + " موجودة", token in idx)
check("واجهة: بطاقات الفئات الست في المعالج",
      idx.count('class="wizCat"') == 6, note=str(idx.count('class="wizCat"')))
check("واجهة: شرائح الفئة الأساسية مخفية (المعالج يحيكها)",
      '<div id="nTypeChips" style="display:none" aria-hidden="true">' in idx)
check("واجهة: الفئة الصريحة تُرسل عند الإنشاء",
      "category: S.newType" in idx)
check("واجهة: زر تغيير الفئة في قائمة الخيارات",
      '"movecat", "🏷️ تغيير الفئة"' in idx)

# ═══ تطابق الفئات بين الواجهة والخادم وقوائم القياسات ═══
check("توافق: فئات الخادم = فئات قوائم القياسات",
      set(bot._PRODUCT_CATEGORIES) == set(bot._CAT_SIZE_TYPES))
check("توافق: أختام 105 متطابقة (خادم/واجهة/عامل)",
      bot.PWA_VERSION == "105"
      and 'APP_VER = "105"' in idx
      and "ceram-pwa-gp-v105" in open(os.path.join(HERE, "sw.js"), encoding="utf-8").read())

print()
print("النتيجة: " + str(len(PASS)) + " ناجح، " + str(len(FAIL)) + " فاشل")
if FAIL:
    print("فاشلة:")
    for f in FAIL:
        print("  - " + f)
sys.exit(1 if FAIL else 0)
