#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_engineering.py — باقة الاختبارات الهندسية (v202) لمخزون السيراميك.
تُشغَّل بلا قاعدة بيانات وبلا خادم: تختبر البدائيات الأمنية الحقيقية
الموجودة في bot.py + سلامة بنية الحزمة والأختام.
التشغيل محليًا:   python -m pytest -q test_engineering.py
التشغيل في CI تلقائيًا عند كل رفع (.github/workflows).
ملاحظة: قيم البيئة وهمية للاستيراد فقط — لا يتصل الملف بأي خدمة.
"""
import os
import re
import sys
import types
from pathlib import Path

# ── بيئة وهمية قبل استيراد bot (الاستيراد يطلبها ولا يتصل بشيء فعلياً) ──
os.environ.setdefault("BOT_TOKEN", "123456:AAEdummy_token_for_tests_only_1234567890")
os.environ.setdefault("ADMIN_IDS", "123456789")
os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost:5432/tests_dummy")
os.environ.pop("RENDER_EXTERNAL_URL", None)  # اختبارات الكوكي تتحكم بها بنفسها

_HERE = Path(__file__).resolve().parent
_CANDIDATE_DIRS = [_HERE, _HERE / "1-الخادم-Render"]
_BOT = next((d / "bot.py" for d in _CANDIDATE_DIRS if (d / "bot.py").exists()), None)
assert _BOT is not None, "لم أجد bot.py بجوار ملف الاختبار"
sys.path.insert(0, str(_BOT.parent))
import bot  # noqa: E402  (الاستيراد المتأخر بعد حقن البيئة)

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_state():
    """حالة نظيفة قبل وبعد كل اختبار — العزل الكامل بين الاختبارات."""
    bot._PWA_IPB.clear()
    bot._PWA_LOGIN_FAILS.clear()
    yield
    bot._PWA_IPB.clear()
    bot._PWA_LOGIN_FAILS.clear()


# ═══════════════════ 1) سقف لكل IP — v201 (_pwa_ip_budget) ═══════════════════

def test_ip_budget_allows_within_limit():
    for _ in range(10):                       # سقف OTP: 10 طلبات في النافذة
        assert bot._pwa_ip_budget("ipb-otp|1.2.3.4", 10, 900) is True


def test_ip_budget_blocks_over_limit():
    for _ in range(10):
        bot._pwa_ip_budget("ipb-otp|1.2.3.4", 10, 900)
    assert bot._pwa_ip_budget("ipb-otp|1.2.3.4", 10, 900) is False


def test_ip_budget_window_slides():
    import time
    old = time.time() - 901                   # طوابع أقدم من النافذة لا تُحسب
    bot._PWA_IPB["ipb-otp|5.6.7.8"] = [old] * 10
    assert bot._pwa_ip_budget("ipb-otp|5.6.7.8", 10, 900) is True


def test_ip_budget_keys_are_independent():
    for _ in range(10):
        bot._pwa_ip_budget("ipb-otp|1.1.1.1", 10, 900)
    # عنوان آخر يبدأ بميزانية كاملة — ومفتاح خدمة أخرى لنفس العنوان كذلك
    assert bot._pwa_ip_budget("ipb-otp|2.2.2.2", 10, 900) is True
    assert bot._pwa_ip_budget("ipb-resend|1.1.1.1", 10, 900) is True


def test_ip_budget_prunes_stale_keys():
    import time
    old = time.time() - 7200
    for i in range(600):                      # فوق عتبة التنظيف 512
        bot._PWA_IPB["stale|%d" % i] = [old]
    assert bot._pwa_ip_budget("fresh|1", 5, 900) is True
    assert len([k for k in bot._PWA_IPB if k.startswith("stale|")]) < 512


# ═══════════════════ 2) حارس التخمين — v29/v121/v122 ═══════════════════

def test_login_gate_allows_clean_key():
    assert bot._pwa_login_gate("1.2.3.4|user") is True


def test_login_fail_locks_after_5():
    for _ in range(5):
        bot._pwa_login_fail("1.2.3.4|user")
    with pytest.raises(bot.PwaLocked) as ei:
        bot._pwa_login_gate("1.2.3.4|user")
    assert 890 <= ei.value.retry_after <= 901  # قفل 15 دقيقة (بعد قابل للفحص)


def test_lock_alert_fires_exactly_once():
    flags = [bot._pwa_login_fail("k|u") for _ in range(5)]
    assert flags == [False, False, False, False, True]   # لحظة التفعيل فقط
    assert bot._pwa_login_fail("k|u") is False           # بعدها لا تكرار للتنبيه


def test_login_clear_unblocks():
    for _ in range(5):
        bot._pwa_login_fail("k|u")
    with pytest.raises(bot.PwaLocked):
        bot._pwa_login_gate("k|u")
    bot._pwa_login_clear("k|u")
    assert bot._pwa_login_gate("k|u") is True


def test_corrupted_state_purged_not_crash():
    # v121/v122: أي قيمة تالفة (نص/قائمة بدل dict) تُنظّف فورًا بلا AttributeError
    bot._PWA_LOGIN_FAILS["bad1"] = "garbage-string"
    bot._PWA_LOGIN_FAILS["bad2"] = ["list", "instead", "of", "dict"]
    assert bot._pwa_login_gate("bad1") is True
    assert bot._pwa_login_fail("bad2") is False   # سُجّلت محاولة على حالة مُصلحة
    assert isinstance(bot._PWA_LOGIN_FAILS["bad2"], dict)


def test_login_window_slides():
    import time
    old = time.time() - 700                   # فوق نافذة الـ10 دقائق
    bot._PWA_LOGIN_FAILS["k|u"] = {"marks": [old] * 4, "until": 0, "alerted": False}
    assert bot._pwa_login_fail("k|u") is False  # المحاولة القديمة انقضت — لم تُفعّل القفل


# ═══════════════════ 3) كلمات المرور scrypt ═══════════════════

def test_password_roundtrip():
    stored = bot._pwa_hash_password("S3cret!pass")
    assert bot._pwa_verify_password("S3cret!pass", stored) is True


def test_password_wrong_rejected():
    stored = bot._pwa_hash_password("S3cret!pass")
    assert bot._pwa_verify_password("wrong-pass", stored) is False


def test_password_salted_uniquely():
    a = bot._pwa_hash_password("same-password")
    b = bot._pwa_hash_password("same-password")
    assert a != b                              # ملح عشوائي لكل تخزين
    assert bot._pwa_verify_password("same-password", a)
    assert bot._pwa_verify_password("same-password", b)


def test_password_tampered_stored_safe():
    stored = bot._pwa_hash_password("pw123456")
    assert bot._pwa_verify_password("pw123456", stored[:-4] + "0000") is False
    assert bot._pwa_verify_password("pw123456", "not-a-valid-format") is False


# ═══════════════════ 4) تحقق المدخلات والتطبيع ═══════════════════

def test_norm_username_strips_space_at_and_emoji():
    assert bot._pwa_norm_username("  Youssef @D1 ") == "youssefd1"
    assert bot._pwa_norm_username("يوسف 🇩🇿") == "يوسف"
    assert bot._pwa_norm_username(None) == ""


def test_gemail_regex():
    assert bot._PWA_GEMAIL_RE.match("user.name@domain.co")
    assert not bot._PWA_GEMAIL_RE.match("bad@@domain.co")
    assert not bot._PWA_GEMAIL_RE.match("no-at-sign")


def test_mask_identifier():
    assert bot._pwa_mask_identifier("ab@example.com") == "a•••@example.com"
    assert bot._pwa_mask_identifier("0551234567") == "05••••67"
    assert bot._pwa_mask_identifier("abc") == "•••"
    assert bot._pwa_mask_identifier(None) == "•••"


# ═══════════════════ 5) أعلام الكوكي حسب السياق — v125 ═══════════════════

class _FakeRequest:
    def __init__(self, origin=None, secure=False):
        self.headers = {"Origin": origin} if origin else {}
        self.secure = secure
        self.url = types.SimpleNamespace(
            origin=lambda: types.SimpleNamespace(__str__=lambda s: origin or "https://x.onrender.com"))

    def __repr__(self):  # يضمن أن str() على الأصل يعمل
        return "fake"


def test_cookie_cross_origin_gets_none_secure():
    kind, secure = bot._pwa_cookie_flags(
        _FakeRequest(origin="https://leroiceramique.github.io"))
    assert kind == "None" and secure is True


def test_cookie_same_origin_gets_lax():
    os.environ.pop("RENDER_EXTERNAL_URL", None)
    kind, secure = bot._pwa_cookie_flags(_FakeRequest(origin=None, secure=False))
    assert kind == "Lax" and secure is False


# ═══════════════════ 6) بنية الحزمة والأختام — حارس الرجوع للخلف ═══════════════════

_DEAD_13 = [
    "_can_caption", "_dimension_variants", "_load_user_perm_states",
    "_org_theme_set", "_push_subs_fetch", "_pwa_api_registration_delete",
    "_sizes_name_by_id", "_theme_logo_stream", "confirm_add_product",
    "db_add_size", "db_delete_product", "db_list_sizes", "get_cached_products",
]

_PAGES_DIRS = [_HERE, _HERE / "2-واجهة-Pages"]


def _read(name):
    p = next((d / name for d in _PAGES_DIRS if (d / name).exists()), None)
    assert p is not None, "لم أجد الملف: " + name
    return p.read_text(encoding="utf-8")


def test_stamps_consistent_across_three_files():
    bot_src = _BOT.read_text(encoding="utf-8")
    idx = _read("index.html")
    sw = _read("sw.js")
    m_bot = re.search(r'PWA_VERSION = "(\d+)"', bot_src)
    m_idx = re.search(r'APP_VER = "(\d+)"', idx)
    m_sw = re.search(r"ceram-pwa-gp-v(\d+)", sw)
    assert m_bot and m_idx and m_sw, "ختم ناقص في أحد الملفات الثلاثة"
    assert m_bot.group(1) == m_idx.group(1) == m_sw.group(1), "الأختام غير متطابقة"


def test_changelog_version_matches_stamp():
    stamp = int(re.search(r'PWA_VERSION = "(\d+)"', _BOT.read_text(encoding="utf-8")).group(1))
    chg = next((_HERE / d / "CHANGELOG.md" for d in ["", "1-الخادم-Render"]
                if (_HERE / d / "CHANGELOG.md").exists()), None)
    head = chg.read_text(encoding="utf-8").lstrip().splitlines()[0]
    m = re.match(r"## v(\d+)", head)
    assert m, "أول إدخال في السجل ليس إصداراً: " + head[:40]
    assert int(m.group(1)) == stamp + 123, "خريطة الإصدار↔الختم انكسرت"


def test_dead_13_stay_dead():
    src = _BOT.read_text(encoding="utf-8")
    for name in _DEAD_13:
        assert not re.search(r"\bdef %s\b" % re.escape(name), src), \
            "دالة ميتة عادت للكود: " + name


def test_route_count_sane():
    src = _BOT.read_text(encoding="utf-8")
    n = len(re.findall(r"app\.router\.add_(?:get|post|delete|put|options)", src))
    assert n >= 140, "عدد المسارات انخفض فجأة: %d" % n


def test_ip_budget_wired_to_three_endpoints():
    src = _BOT.read_text(encoding="utf-8")
    assert len(re.findall(r'_pwa_ip_budget, "ipb-(?:otp|resend|reg)\|', src)) == 3


def test_audit_labels_include_rate_limited():
    assert bot.AUDIT_LABELS.get("rate_limited") == "⏳ تجاوز سقف الإرسال (IP)"
    for k in ("login", "login_fail", "lockout", "brute_force_lock"):
        assert k in bot.AUDIT_LABELS


def test_owner_gate_still_first_class():
    # حماية صاحب البوت (v193) لم تُمس: الاسم موجود وضمان المالك قبل الفحص
    src = _BOT.read_text(encoding="utf-8")
    assert "_pwa_ensure_owner" in src and "_OWNER_LOGIN" in src


# ═══════════════════ 7) ختم 117 (v240): الجرد الفعلي الشامل + مركز طلبات الانضمام ═══════════════════

def test_stocktake_permission_exists_and_defaults_closed():
    # الصلاحية الجديدة مسجلة بأسمها وملصقها، والافتراضي للفئات = مغلق
    # (الجرد كان للمدراء حصراً — لا يتغير سلوك أحد حتى يمنحه المالك صراحة)
    assert bot.PERM_STOCKTAKE == "stocktake"
    assert bot.PERM_LABELS.get("stocktake") == "🧮 الجرد الفعلي الشامل"
    assert "stocktake" not in bot.ROLE_PERM_CATALOG.get(bot.ROLE_STOCK, ())
    assert "stocktake" not in bot.ROLE_PERM_CATALOG.get(bot.ROLE_SELLER, ())
    # المدراء بالفئة يمتلكونها دائماً كما كل الصلاحيات
    m = bot._pwa_perm_map({"role": bot.ROLE_ADMIN, "id": 1, "telegram_id": None})
    assert m.get("stocktake") is True


def test_stocktake_round_key_registered():
    # مفتاح الجولة في app_settings — يُنشأ ذاتياً عند أول قراءة
    assert bot._PWA_STK_ROUND_KEY == "stocktake_started_at"


def test_stocktake_handlers_and_routes_wired():
    # المعالجات موجودة والمسارات الخمسة مسجلة في register_pwa_routes
    for name in ("_pwa_api_stocktake_list", "_pwa_api_stocktake_save",
                 "_pwa_api_stocktake_start", "pwa_stocktake_handler",
                 "pwa_stocktake_set_handler", "pwa_stocktake_start_handler",
                 "_pwa_api_joinreqs", "_pwa_api_joinreq_reinstate",
                 "pwa_joinreqs_handler", "pwa_joinreq_reinstate_handler"):
        assert callable(getattr(bot, name, None)), "مفقود: " + name
    src = _BOT.read_text(encoding="utf-8")
    for route in ("/api/stocktake", "/api/stocktake/set", "/api/stocktake/start",
                  "/api/joinreqs", "/api/joinreqs/reinstate"):
        assert route in src, "مسار غير مسجل: " + route


def test_stocktake_schema_table_and_ui_layers_present():
    src = _BOT.read_text(encoding="utf-8")
    # الجدول الجديد ضمن المخطط — CREATE IF NOT EXISTS فقط، بلا حذف
    assert "CREATE TABLE IF NOT EXISTS pwa_stocktake" in src
    assert "idx_pwa_stocktake_at" in src
    # طبقتا الواجهة محقونتان بحصن الحقن الذاتي في كل نسخة صفحة
    for marker in ("__v240jr", "__v240stk", 'id="v240jr"', 'id="v240stk"',
                   "stkOpenBtn", "jrOpenBtn", "/api/stocktake/set",
                   "/api/joinreqs/reinstate"):
        assert marker in src, "طبقة الواجهة ناقصة: " + marker


def test_reconcile_gate_uses_stocktake_permission():
    # بوابة الجرد في _pwa_api_qty فُتحت لصاحب الصلاحية دون مساس سلوك المدراء
    src = _BOT.read_text(encoding="utf-8")
    m = re.search(r'elif qtype == "reconcile":(.{0,600})', src, re.S)
    assert m, "بوابة reconcile مفقودة"
    seg = m.group(1)
    assert "PERM_STOCKTAKE" in seg and "الجرد للمدراء أو لمن يملك صلاحية الجرد الفعلي" in seg


def test_stocktake_save_no_hard_delete():
    # لا DELETE ولا DROP في كتلة الجرد/طلبات الانضمام — إنشاء وقراءة وتحديث حالة فقط
    src = _BOT.read_text(encoding="utf-8")
    start = src.index("_PWA_STK_ROUND_KEY = ")
    seg = src[start:start + 60000]
    assert "DROP " not in seg and "DELETE FROM pwa_stocktake" not in seg
    assert "INSERT INTO pwa_stocktake" in src and "ON CONFLICT (product_id) DO UPDATE" in src


# ═══════════════════ 8) ختم 118 (v241): إصلاح window.S + حذف الحساب المكرر ═══════════════════

def test_session_state_exposed_on_window_in_both_pages():
    # بلاغ المالك: «مركز طلبات الانضمام يرد عليّ للمديرين وأنا مدير النظام» +
    # «الجرد الشامل لم يظهر» — الجذر: S معرّفة const فلا تُلحق بنافذة المتصفح،
    # وكل الطبقات المحقونة تقرأ window.S فيفشل الفحص دائماً. التعرض الإجباري
    # window.S = S إصلاح الجذر — غيابه في أي من الصفحتين يعيد الخلل.
    for fname in ("index.html", "pwa.html"):
        src = _read(fname)
        assert re.search(r"window\.S\s*=\s*S\s*;", src), \
            "window.S = S مفقود في " + fname + " — بوابات الطبقات ستفشل مجدداً"


def test_me_payload_includes_row_id():
    # بهوية الصف (users.id) يفرّق الفرق بين «حسابي أنت» والنسخة المكررة
    # بنفس معرف تلغرام — أساس إصلاح حذف الحساب المكرر في الواجهة
    src = _BOT.read_text(encoding="utf-8")
    m = re.search(r'def _pwa_api_me.*?return \{"ok": True, "user": \{(.*?)\}, "perms"', src, re.S)
    assert m, "بنية /api/me تغيرت"
    assert '"id": user.get("id")' in m.group(1), "users.id مفقود من /api/me"


def test_purge_allows_duplicate_rows_but_never_the_session_row():
    # ختم 118: النسخة المكررة (نفس معرف تلغرام بصف users مختلف) قابلة للحذف
    # النهائي — وصف الجلسة الحي ممنوع حذفه دائماً فضمان المالك سالم
    src = _BOT.read_text(encoding="utf-8")
    seg = src[src.index("def _pwa_api_user_purge"):src.index("def _pwa_api_users(")]
    assert 'uid_v == user["id"]' in seg, "حارس صف الجلسة الحي مفقود"
    assert "_dup_of_me" in seg, "منطق النسخة المكررة مفقود"
    assert "_same_tid_left" in seg, "حارس الجداول المفتاحية بمعرف تلغرام مفقود"
    # الجداول المفتاحية بمعرف تلغرام تُمسح فقط حين لا يبقى صف آخر بنفس المعرف
    assert seg.index("_same_tid_left") < seg.index('_del("user_permissions"'), \
        "مسح الصلاحيات بمعرف تلغرام لم يتقيّد ببقاء الصف الأساسي"
    # تدقيق user_purge يوثّق سياق النسخة المكررة
    assert "res.get(\"duplicate\")" in src, "تدقيق الحذف لا يوثّق سياق المكرر"


def test_usrrow_self_by_row_identity():
    # بطاقة المستخدم: «أنت» بهوية الصف لا بمعرف تلغرام — النسخة المكررة
    # بنفس معرف تلغرام لم تعد تختفي أزرار إدارتها
    for fname in ("index.html", "pwa.html"):
        src = _read(fname)
        assert "u.id === S.user.id" in src, "مقارنة هوية الصف مفقودة في " + fname


# ── P1: حماية الحصص المجانية ──────────────────────────────────────────
def test_quota_level_thresholds():
    assert bot._quota_level(0) == "ok"
    assert bot._quota_level(69.9) == "ok"
    assert bot._quota_level(70) == "warn"
    assert bot._quota_level(89.9) == "warn"
    assert bot._quota_level(90) == "critical"


def test_keepalive_window():
    assert bot._keepalive_window_open(7, 7, 20)
    assert bot._keepalive_window_open(19, 7, 20)
    assert not bot._keepalive_window_open(20, 7, 20)
    assert not bot._keepalive_window_open(3, 7, 20)
    assert bot._keepalive_window_open(23, 22, 6)   # نافذة تعبر منتصف الليل
    assert bot._keepalive_window_open(5, 22, 6)
    assert not bot._keepalive_window_open(12, 22, 6)


def test_daily_backup_slot_catchup():
    import datetime as _dt
    tz = _dt.timezone(_dt.timedelta(hours=1))
    assert bot._daily_backup_slot(_dt.datetime(2026, 12, 30, 18, tzinfo=tz), 17) == "2026-12-30_17"
    assert bot._daily_backup_slot(_dt.datetime(2026, 12, 30, 8, tzinfo=tz), 17) == "2026-12-29_17"
    assert bot._daily_backup_slot(_dt.datetime(2026, 1, 1, 0, tzinfo=tz), 17) == "2025-12-31_17"


def test_watchdog_lets_neon_sleep():
    assert bot._watchdog_sleep_seconds(False, 0) == 900
    assert bot._watchdog_sleep_seconds(False, 7) == 900
    assert bot._watchdog_sleep_seconds(False, 8) == 21600
    assert bot._watchdog_sleep_seconds(True, 0) == 21600


def test_backup_retention_gfs():
    import datetime as _dt
    today = _dt.date(2026, 12, 30)
    paths = [
        "backups/backup_2026-12-30_17-00.json",
        "backups/backup_2026-12-30_09-00.json",   # نفس اليوم — الأحدث فقط يبقى يومياً
        "backups/backup_2026-12-29_17-00.json",
        "backups/backup_2026-12-20_17-00.json",   # أسبوعي
        "backups/backup_2026-11-15_17-00.json",   # شهري
        "backups/backup_2026-08-01_17-00.json",   # أقدم من 3 أشهر — يُحذف
        "backups/notes.json",                      # بلا تاريخ — لا يُحتفظ به
    ]
    keep = bot._backup_retention_keep(paths, today=today)
    assert "backups/backup_2026-12-30_17-00.json" in keep
    assert "backups/backup_2026-12-29_17-00.json" in keep
    assert "backups/backup_2026-11-15_17-00.json" in keep
    assert "backups/backup_2026-08-01_17-00.json" not in keep
    assert "backups/notes.json" not in keep


def test_build_static_allowlist_never_publishes_server():
    # P2: نشر جذر المستودع على Cloudflare كان سيعرّض bot.py والوثائق —
    # قائمة السماح واجهة فقط، ولا ملف خادم أو سر فيها أبداً
    import build_static
    for name in build_static.ALLOWLIST:
        assert name not in ("bot.py", ".env", "AGENTS.md", "render.yaml"), name
        assert not name.endswith((".py", ".md", ".toml", ".yml")), name
    assert "index.html" in build_static.ALLOWLIST
    assert "version.json" in build_static.ALLOWLIST
    # pwa.html نسخة خادم — لا تُنشر ثابتة، والتحويل يقود للجذر
    assert "pwa.html" not in build_static.ALLOWLIST
    assert "_redirects" in build_static.ALLOWLIST
    assert len(build_static.ALLOWLIST) == 9


def test_frontend_drift_ratchet():
    # P3: انجراف الواجهتين ينقص فقط — زيادة عن خط الأساس تعني إصلاحاً
    # وصل لواجهة ولم يصل للأخرى
    import check_frontend_drift as drift
    r = drift.drift_report(_read("index.html"), _read("pwa.html"))
    assert len(r["drifted"]) <= drift.BASELINE_DRIFTED, \
        "انجراف جديد: " + ", ".join(r["drifted"][:10])
    assert len(r["only_pwa"]) <= drift.BASELINE_ONLY_PWA, \
        "دوال ويب بلا نظير تطبيق: " + ", ".join(r["only_pwa"])


# ═══════════ ختم 145: صلاحية مساعد Le Roi AI — مخفي افتراضياً ═══════════

def test_ai_assistant_permission_registered_and_defaults_closed():
    assert bot.PERM_AI_ASSISTANT == "ai_assistant"
    assert "مساعد Le Roi AI" in bot.PERM_LABELS["ai_assistant"]
    assert bot.PERM_AI_ASSISTANT in bot.UPERM_MATRIX  # منح لكل مستخدم
    for role in (bot.ROLE_SELLER, bot.ROLE_STOCK, bot.ROLE_EXTERNAL,
                 bot.ROLE_CUSTOMER):
        assert "ai_assistant" not in bot.ROLE_PERM_CATALOG.get(role, ())
        assert bot.role_perm_enabled(role, "ai_assistant") is False
    assert bot.role_perm_enabled(bot.ROLE_PENDING, "ai_assistant") is False
    # المدراء فقط افتراضياً
    for role in (bot.ROLE_ADMIN, bot.ROLE_MANAGER):
        m = bot._pwa_perm_map({"role": role, "id": None})
        assert m["ai_assistant"] is True
    m = bot._pwa_perm_map({"role": bot.ROLE_SELLER, "id": None})
    assert m["ai_assistant"] is False


def test_ai_assistant_granted_by_role_and_by_user(monkeypatch):
    import time as _t
    # منح لفئة كاملة من مصفوفة القوالب
    bot._ROLE_PERM_CACHE[bot.ROLE_SELLER] = (
        _t.monotonic() + 60, {"ai_assistant": True})
    try:
        assert bot.role_perm_enabled(bot.ROLE_SELLER, "ai_assistant") is True
    finally:
        bot._ROLE_PERM_CACHE.clear()
    # منح لمستخدم بعينه (تجاوز صريح) رغم فئته المغلقة
    monkeypatch.setattr(bot, "_userrow_by_uid",
                        lambda uid: {"id": uid, "telegram_id": None,
                                     "role": bot.ROLE_STOCK})
    monkeypatch.setattr(bot, "_uid_has_override", lambda uid: True)
    monkeypatch.setattr(bot, "get_user_perm_states_by_uid",
                        lambda uid: {"ai_assistant": True})
    m = bot._pwa_perm_map({"role": bot.ROLE_STOCK, "id": 77})
    assert m["ai_assistant"] is True
    # وسحب صريح من مستخدم يغلقها حتى لو فئته ممنوحة
    monkeypatch.setattr(bot, "get_user_perm_states_by_uid",
                        lambda uid: {"ai_assistant": False})
    bot._ROLE_PERM_CACHE[bot.ROLE_STOCK] = (
        _t.monotonic() + 60, {"ai_assistant": True})
    try:
        m = bot._pwa_perm_map({"role": bot.ROLE_STOCK, "id": 77})
        assert m["ai_assistant"] is False
    finally:
        bot._ROLE_PERM_CACHE.clear()


def test_ai_handlers_block_denied_user(monkeypatch):
    import asyncio

    async def _auth(_req):
        return {"id": 9, "role": bot.ROLE_SELLER, "telegram_id": None}
    monkeypatch.setattr(bot, "_pwa_auth_user", _auth)
    monkeypatch.setattr(bot, "_pwa_guard", lambda u, n: (u, None))
    monkeypatch.setattr(bot, "_userrow_by_uid",
                        lambda uid: {"id": uid, "telegram_id": None,
                                     "role": bot.ROLE_SELLER})
    monkeypatch.setattr(bot, "get_user_perm_states_by_uid", lambda uid: {})
    monkeypatch.setattr(bot, "_uid_has_override", lambda uid: True)
    bot._ROLE_PERM_CACHE.clear()

    class _Req:
        method = "GET"
        query = {}
        async def json(self):
            return {"message": "x", "id": 1, "audio": "", "mime": "audio/webm"}
    for handler in (bot.pwa_ai_chat_handler, bot.pwa_ai_transcribe_handler,
                    bot.pwa_ai_confirm_handler, bot.pwa_ai_history_handler,
                    bot.pwa_ai_tools_handler, bot.pwa_ai_memory_handler):
        resp = asyncio.run(handler(_Req()))
        assert resp.status == 403, handler.__name__
    # والمدير يجتاز البوابة نفسها
    assert bot._pwa_ai_forbidden({"role": bot.ROLE_ADMIN, "id": None}) is None
    assert bot._pwa_ai_forbidden(
        {"role": bot.ROLE_SELLER, "id": None}).status == 403


def test_ai_frontend_hidden_without_permission():
    for name in ("index.html", "pwa.html"):
        src = (_HERE / name).read_text(encoding="utf-8")
        assert "window.S.perms.ai_assistant" in src, name
        assert 'aiBrainEl("lraiPanel").style.display = "none"' in src, name
        assert 'aiBrainEl("lraiHint").style.display = "none"' in src, name
