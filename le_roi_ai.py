#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Le Roi AI — العقل التشغيلي داخل تطبيق المخزون (ختم 142).

وحدة مستقلة بحقن تبعيات (host) من bot.py: لا استيراد دائري، ولا نظام
مخزون موازٍ، ولا تحكم في DOM. كل أداة تستدعي وظائف التطبيق الحقيقية
عبر host، وتتحقق من النتيجة بقراءة الصف الفعلي من قاعدة البيانات.

المزود: واجهة متوافقة مع OpenAI (افتراضياً Z.ai GLM-4.5-flash المجاني)
عبر AI_API_KEY / AI_API_BASE / AI_MODEL من البيئة. بلا مفتاح لا يوجد
«عقل كلمات مفتاحية» متنكر — المحادثة تقول ذلك صراحة وتبقى الأدوات
القرائية (السجل/الذاكرة/الفهرس) متاحة عبر مساراتها.

ختم 146: مزود احتياطي مجاني تلقائي (افتراضياً Groq) عبر
AI_FALLBACK_API_KEY / AI_FALLBACK_API_BASE / AI_FALLBACK_MODEL —
عند نفاد حصة الأساسي (429) أو موت مفتاحه (401/403) أو عطله
(5xx/شبكة) يخدم الاحتياطي نفس الطلب دون أن يشعر المستخدم، مع
تهدئة 30 دقيقة للأساسي بعد 429. بلا مفتاح احتياطي السلوك كما كان.

ختم 161 (حل الحصة): مسار محلي حتمي للأوامر البسيطة بلا أي نداء
LLM، ومزود احتياطي ثالث مجاني عبر AI_FALLBACK2_API_KEY /
AI_FALLBACK2_API_BASE / AI_FALLBACK2_MODEL (افتراضياً OpenRouter)
في سلسلة أساسي←Groq←ثالث، وتنبيه عند 80% من AI_DAILY_BUDGET.
"""
import asyncio
import base64
import copy
import csv
import io
import difflib
import json
import logging
import os
import re
import time
import unicodedata
import uuid
from collections import deque

log = logging.getLogger("le_roi_ai")

MEMORY_KINDS = ("product_rule", "business_rule", "preference",
                "correction", "context", "task")
VIEWS = ("v-home", "v-inv", "v-ord", "v-mov", "v-oil", "v-users", "v-set")
MAX_TOOL_STEPS = 5
HISTORY_LIMIT = 8
CATALOG_TTL = 60


# ───────────────────────── تطبيع وفهم المنتجات ─────────────────────────

_AR_MAP = str.maketrans({
    "إ": "ا", "أ": "ا", "آ": "ا", "ة": "ه", "ى": "ي", "ؤ": "و",
    "ئ": "ي", "ـ": "", "ٰ": "",
})


def normalize_name(text):
    """تطبيع اسم منتج/استعلام: حروف عربية، لكنات فرنسية، قياسات.

    60/120 و120/60 و60x120 كلها تصبح الرمز نفسه «60x120» (ترتيب
    تصاعدي) — مطابقة لروح بحث التطبيق الذي يعامل الاتجاهين سواء.
    """
    s = unicodedata.normalize("NFKD", str(text or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.translate(_AR_MAP).lower()
    s = re.sub(r"(\d+)\s*[/x×]\s*(\d+)",
               lambda m: "%dx%d" % tuple(sorted((int(m.group(1)),
                                                  int(m.group(2))))), s)
    s = re.sub(r"[^\w\s]", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


_SYNONYMS = {
    "بيج": "beige", "ريليف": "relief", "ديكور": "decor",
    "رخام": "marbre", "ابيض": "blanc", "اسود": "noir",
    "باركي": "parquet", "باركيه": "parquet", "بلوط": "chene",
    "شين": "chene", "تيراكوتا": "terracotta", "طين": "terracotta",
    "شانيل": "chanel", "متيف": "motif", "موتيف": "motif",
    "نبته": "plante", "نبات": "plante", "حجر": "pierre",
    "بيير": "pierre", "بوسكا": "bosquet", "هيتر": "hetre",
    "زان": "hetre", "باتي": "bati", "سيراميك": "ceram",
    "رين": "rain", "مارفيل": "marfil", "دالاس": "dallas",
}


def _canon_tokens(text):
    return [_SYNONYMS.get(t, t) for t in normalize_name(text).split()]


def _tokens(text):
    return normalize_name(text).split()


def _edit_distance(a, b):
    if abs(len(a) - len(b)) > 2:
        return 3
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[-1] + 1,
                           prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _token_sim(t, u):
    if t == u:
        return 1.0
    if len(t) >= 3 and (u.startswith(t) or t.startswith(u)):
        return 0.88
    if len(t) >= 4 and (t in u or u in t):
        return 0.82
    ratio = difflib.SequenceMatcher(None, t, u).ratio()
    if len(t) >= 4 and _edit_distance(t, u) <= 1:
        ratio = max(ratio, 0.86)
    elif len(t) >= 6 and _edit_distance(t, u) <= 2:
        ratio = max(ratio, 0.76)
    return ratio


def score_product(query, name):
    """درجة 0..100: تام > جزئي/مرادفات/أخطاء إملائية. الرموز
    المميزة الزائدة (relief/decor) تنقص الدرجة فلا يختار القريب بصمت."""
    qt, nt = _canon_tokens(query), _canon_tokens(name)
    if not qt or not nt:
        return 0
    if qt == nt:
        return 100
    qs, ns = set(qt), set(nt)
    if qs == ns:
        return 96
    # ختم 160 (من السجل): كل رموز الاستعلام موجودة حرفياً في الاسم
    # تتفوق دائماً على القريب ضبابياً — Dallas beige فوق Damas beige
    # وRain marfil فوق Mara marfil وMineral beige فوق Ardisia beige.
    if qs < ns:
        score = max(72, 92 - 2 * len(ns - qs))
        if nt[:len(qt)] == qt:  # الاسم يبدأ بالاستعلام حرفياً
            score = min(95, score + 4)
        return score
    if ns < qs:
        return max(45, 80 - 6 * len(qs - ns))
    sims = [max((_token_sim(t, u) for u in nt), default=0) for t in qt]
    ratio = sum(sims) / len(sims)
    cover = sum(1 for x in sims if x >= 0.75) / len(sims)
    extra = len(ns - qs)
    # سقف للضبابي: لا يتجاوز أبداً مطابقة حرفية كاملة الرموز
    return min(78, max(0, int(round(58 * ratio + 38 * cover
                                     - 3 * extra))))


def _exact_token_match(query, name):
    """كل رموز الاستعلام موجودة حرفياً (بعد المرادفات) في الاسم."""
    qt = set(_canon_tokens(query))
    return bool(qt) and qt <= set(_canon_tokens(name))


def rank_products(query, products, limit=8):
    # ختم 162: عند وجود مطابقة دقيقة بكل الرموز نعرضها وحدها —
    # «Chanel beige» يعرض متغيراته فقط، لا Axel/Carla beige لمجرد
    # اشتراك كلمة beige. الاقتراحات الضبابية فقط عند غياب الدقيق،
    # وبحد أقصى 5.
    scored, exact = [], []
    for p in products:
        sc = score_product(query, p.get("name"))
        if sc >= 30:
            scored.append((sc, p))
            if _exact_token_match(query, p.get("name")):
                exact.append((sc, p))
    chosen = exact if exact else scored
    cap = limit if exact else min(limit, 5)
    chosen.sort(key=lambda x: (-x[0],
                               str(x[1].get("name") or "").lower()))
    return [{"id": p.get("id"), "name": p.get("name"),
             "qty": p.get("quantity"), "min": p.get("minimum_stock"),
             "pal": p.get("palette_boxes"), "location": p.get("location"),
             "price": p.get("selling_price"), "score": sc,
             "exact": bool(exact)}
            for sc, p in chosen[:cap]]


# كلمات حشو/سياق (بيع/عميل/سبب/كمية/وحدة) لا تكون اسم سلعة.
# تُحذف فقط في بحث الاحتياط، بعد تجربة الاستعلام الأصلي كما هو.
_FILLER_TOKENS = {
    "بيع", "بعت", "بيعة", "شراء", "شريت", "عميل", "زبون", "العميل",
    "الزبون", "سبب", "لسبب", "لحسان", "حسان", "لصالح", "علبة", "علبه",
    "علب", "كرتون", "كراتين", "قطعة", "قطعه", "قطع", "palette",
    "palettes", "باليت", "زيد", "أضف", "اضف", "نقص", "خرج", "أخرج",
    "اخرج", "دخل", "شحال", "كم", "عندي", "كاين", "يوجد", "توجد",
    "في", "من", "إلى", "الى", "ل", "و", "ثم", "بعد", "قبل", "اليوم",
    "غدا", "أمس", "امس", "vente", "vendu", "client", "raison",
    "ajoute", "retire", "combien", "stock", "produit", "سلعة",
    "السلعة", "منتج", "المنتج", "اسم", "الاسم",
}


def _fallback_queries(query):
    """مرشحات بحث من كامل الجملة: اسم السلعة قد يكون في الأول أو
    الوسط أو الأخير، بعد السبب/العميل/الكمية. نولّد أجزاء متصلة
    من الأطول إلى الأقصر بعد حذف الحشو والأعداد المستقلة (مع إبقاء
    رموز القياس مثل 60x120)، حتى لا نقول «لا توجد» قبل تجربة
    بقية عبارات الجملة."""
    toks = [t for t in _tokens(query)
            if t not in _FILLER_TOKENS and not t.isdigit()]
    out, seen = [], set()
    for size in range(len(toks), 0, -1):
        for i in range(0, len(toks) - size + 1):
            cand = " ".join(toks[i:i + size])
            if cand and cand not in seen:
                seen.add(cand)
                out.append(cand)
    return out


def _fallback_exact(query, products):
    """أطول جزء من الجملة يطابق اسم منتج تطابقاً تاماً.
    يعيد (مرشحات_تامة, الاستعلام_المطابق) أو ([], None).
    الأطول أولاً يحفظ تمييز المتغيرات: «chanel beige relief»
    يفوز على «chanel beige» ولا يُختار القريب بصمت."""
    queries = _fallback_queries(query)
    by_size = {}
    for cand in queries:
        by_size.setdefault(len(cand.split()), []).append(cand)
    for size in sorted(by_size, reverse=True):
        exact, matched = {}, None
        for cand in by_size[size]:
            for r in rank_products(cand, products):
                if r["score"] >= 96:
                    exact[r["id"]] = r
                    matched = matched or cand
        if exact:
            return list(exact.values()), matched
    return [], None


def resolve_product(query, products):
    """حسم منتج بالاسم: ok فقط عند تطابق تام وحيد أو تفوق واضح؛
    غير ذلك ambiguous مع مرشحين ليُسأل المستخدم — لا تخمين صامت.
    ختم 151: إن لم يُحسم الاستعلام كما هو (اسم السلعة آخر الجملة
    بعد سبب/عميل/كمية)، جرّب أجزاء الجملة كاملة قبل «غير موجود»."""
    ranked = rank_products(query, products)
    if ranked:
        top = ranked[0]
        exact = [r for r in ranked if r["score"] >= 96]
        if len(exact) == 1:
            return {"status": "ok", "product": exact[0],
                    "candidates": ranked}
        if len(exact) > 1:
            return {"status": "ambiguous", "candidates": ranked}
        second = ranked[1]["score"] if len(ranked) > 1 else 0
        if top["score"] >= 72 and top["score"] - second >= 14:
            return {"status": "ok", "product": top,
                    "candidates": ranked}
    exact, matched = _fallback_exact(query, products)
    if len(exact) == 1:
        return {"status": "ok", "product": exact[0],
                "candidates": exact, "matched_query": matched}
    if len(exact) > 1:
        return {"status": "ambiguous", "candidates": exact,
                "matched_query": matched}
    if not ranked:
        return {"status": "not_found", "candidates": []}
    return {"status": "ambiguous", "candidates": ranked}


CATEGORIES = ("motif", "120/60", "plante", "parquet", "pierre", "other")


def product_category(name):
    """فئة السلعة بقواعد التطبيق نفسها (typeOfName): بادئة الفئة
    أسبق من رمز القياس، و120/60 تُعرف برمزها في أي موضع."""
    n = str(name or "").strip().lower()
    for cat in ("motif", "plante", "parquet", "pierre"):
        if n.startswith(cat):
            return cat
    if re.search(r"(^|\s)(120/60|120x60|120×60)(?=\s|$)", n):
        return "120/60"
    return "other"


def category_counts(products):
    """عدد حقيقي لكل فئة من صفوف القاعدة (غير المؤرشفة) — ختم 160:
    لا عدّ لنتائج بحث مقتطعة ولا حفظ أعداد في الذاكرة."""
    counts = {c: 0 for c in CATEGORIES}
    for p in products or []:
        if not p.get("archived"):
            counts[product_category(p.get("name"))] += 1
    return counts


def clean_reason(reason, user_message=""):
    """سبب الحركة من كلمات المستخدم الصريحة فقط. كلمات التفريغ
    الخاطئة/المخترعة لا تدخل السجل: إن لم تكن كلمات السبب في رسالة
    المستخدم (بعد التطبيع/المرادفات) يُحذف السبب بدل تلويث الحركة."""
    r = str(reason or "").strip()
    if not r or r in ("Le Roi AI", "—", "-"):
        return ""
    if len(r) > 160:
        r = r[:160].strip()
    msg = set(_canon_tokens(user_message))
    toks = [t for t in _canon_tokens(r) if t not in _FILLER_TOKENS]
    if user_message and toks and not any(t in msg for t in toks):
        return ""
    # حشو/ضجيج بلا معنى واضح
    if toks and all(len(t) <= 2 for t in toks):
        return ""
    return r


def palette_boxes(factor, palettes):
    """تحويل Palette→علب بأعداد صحيحة موجبة فقط؛ بلا معامل = خطأ
    صريح يُسأل عنه المستخدم، ولا يُفترض أي رقم."""
    try:
        f = int(factor)
    except (TypeError, ValueError):
        return None, "معامل Palette غير مسجل لهذه السلعة — اسأل المستخدم عن عدد العلب في Palette ولا تفترض قيمة."
    if isinstance(palettes, bool) or not isinstance(palettes, int):
        return None, "عدد Palette يجب أن يكون عددًا صحيحًا موجبًا."
    if f < 1:
        return None, "معامل Palette غير صالح — اسأل المستخدم عن عدد العلب في Palette."
    if palettes < 1 or palettes > 100000:
        return None, "عدد Palette خارج النطاق المعقول."
    return f * palettes, None


# ───────────────────────── طبقة المزود ─────────────────────────

class ProviderError(Exception):
    def __init__(self, message, status=None, transient=False, detail=""):
        super().__init__(message)
        self.status = status
        self.transient = transient
        # سبب قصير من جسم رد المزود (منقّى من أي مفتاح) للتشخيص فقط
        self.detail = detail or ""


def _scrub_provider_text(txt, api_key=""):
    """تنقية جسم خطأ المزود قبل التسجيل/العرض: لا مفاتيح أبداً."""
    out = str(txt or "")
    if api_key:
        out = out.replace(api_key, "***")
    out = re.sub(r"(?i)(api[_-]?key|authorization|bearer)\s*[:=]?\s*"
                 r"[A-Za-z0-9_\-\.]{8,}", r"\1 ***", out)
    out = re.sub(r"\bAIza[0-9A-Za-z_\-]{10,}\b", "***", out)
    out = re.sub(r"\bsk-[0-9A-Za-z_\-]{10,}\b", "***", out)
    return out.strip()[:300]


class OpenAICompatibleProvider:
    """مزود محادثة متوافق مع OpenAI مع استدعاء أدوات.

    الإعداد من البيئة حصراً؛ المفتاح لا يُطبع ولا يُسجَّل ولا يصل
    إلى الواجهة. إعادة محاولة واحدة عند فشل عابر (429/5xx/مهلة).
    """

    def __init__(self, api_key=None, base=None, model=None, timeout=60,
                 sleep=None, transport=None, label=None,
                 transcribe_model=None):
        self.api_key = (api_key if api_key is not None
                        else os.getenv("AI_API_KEY", "")).strip()
        self.base = (base or os.getenv(
            "AI_API_BASE", "https://api.z.ai/api/paas/v4")).strip().rstrip("/")
        self.model = (model or os.getenv(
            "AI_MODEL", "glm-4.5-flash")).strip() or "glm-4.5-flash"
        self.timeout = timeout
        self._sleep = sleep or asyncio.sleep
        # نقل قابل للحقن للاختبارات: async (url, headers, payload)
        # -> (status, dict|str). الإنتاج None = aiohttp.
        self._transport = transport
        # اسم قصير للمزود للسجل/الاستهلاك فقط — لا مفتاح فيه أبداً
        self.label = label or self._derive_label()
        self.transcribe_model = (
            transcribe_model
            or os.getenv("AI_FALLBACK_TRANSCRIBE_MODEL", "")
            or "whisper-large-v3-turbo").strip()
        # آخر خدمة ناجحة {provider, model} لحساب الاستهلاك
        self.last_served = None

    def _derive_label(self):
        base = (self.base or "").lower()
        if "generativelanguage.googleapis.com" in base:
            return "gemini"
        if "groq.com" in base:
            return "groq"
        if "openrouter.ai" in base:
            return "openrouter"
        if "z.ai" in base or "bigmodel" in base:
            return "zai"
        return "primary"

    @property
    def configured(self):
        return bool(self.api_key)

    @property
    def is_gemini(self):
        return "generativelanguage.googleapis.com" in (self.base or "")

    @property
    def is_groq(self):
        return "groq.com" in (self.base or "")

    @property
    def can_transcribe(self):
        return self.configured and (self.is_gemini or self.is_groq)

    async def chat(self, messages, tools, attempts=2):
        if not self.configured:
            raise ProviderError("AI_API_KEY غير مضبوط على الخادم.")
        last = None
        for attempt in range(1, max(1, attempts) + 1):
            try:
                out = await self._call(messages, tools)
                out["provider"] = self.label
                self.last_served = {"provider": self.label,
                                    "model": out.get("model") or self.model}
                return out
            except ProviderError as e:
                last = e
                if not e.transient or attempt >= attempts:
                    raise
                await self._sleep(1.5)
        raise last

    async def _call(self, messages, tools):
        payload = {"model": self.model, "temperature": 0.3,
                   "max_tokens": 1500, "messages": messages}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if self._transport is not None:
            status, data = await self._transport(
                self.base + "/chat/completions",
                {"Authorization": "Bearer " + self.api_key,
                 "Content-Type": "application/json"}, payload)
            if status >= 300:
                txt = _scrub_provider_text(
                    data if isinstance(data, str)
                    else json.dumps(data, ensure_ascii=False),
                    self.api_key)
                log.warning("AI provider HTTP %d: %s", status, txt)
                raise ProviderError(
                    "مزود الذكاء الاصطناعي رد بخطأ HTTP %d" % status,
                    status=status,
                    transient=status in (408, 429) or status >= 500,
                    detail=txt)
            return self._parse_chat(data)
        import aiohttp
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as sess:
                async with sess.post(
                        self.base + "/chat/completions",
                        headers={"Authorization": "Bearer " + self.api_key,
                                 "Content-Type": "application/json"},
                        json=payload) as resp:
                    if resp.status >= 300:
                        txt = _scrub_provider_text(
                            await resp.text(), self.api_key)
                        log.warning("AI provider HTTP %d: %s",
                                    resp.status, txt)
                        raise ProviderError(
                            "مزود الذكاء الاصطناعي رد بخطأ HTTP %d"
                            % resp.status,
                            status=resp.status,
                            transient=resp.status in (408, 429)
                            or resp.status >= 500,
                            detail=txt)
                    data = await resp.json()
        except ProviderError:
            raise
        except Exception as e:   # مهلة/شبكة — عابر
            raise ProviderError("تعذر الوصول إلى مزود الذكاء الاصطناعي: "
                                + type(e).__name__, transient=True)
        return self._parse_chat(data)

    def _parse_chat(self, data):
        try:
            msg = data["choices"][0]["message"]
        except Exception:
            raise ProviderError("رد غير مفهوم من مزود الذكاء الاصطناعي.")
        calls = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            raw = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else dict(raw)
            except Exception:
                args = {}
            # ختم 143: نحتفظ بكائن tool_call الخام كما أرسله المزود
            # ونعيده حرفياً في رسالة المساعد التالية. Gemini 3.x يرفض
            # (HTTP 400) نتائج الأدوات إن غاب thought_signature داخل
            # extra_content.google — وإعادة البناء اليدوية كانت تسقطه.
            raw_tc = copy.deepcopy(tc) if isinstance(tc, dict) else {}
            cid = raw_tc.get("id") or uuid.uuid4().hex[:12]
            raw_tc["id"] = cid
            raw_tc.setdefault("type", "function")
            calls.append({"id": cid,
                          "name": fn.get("name") or "", "arguments": args,
                          "raw": raw_tc})
        usage = data.get("usage") or {}
        return {"content": msg.get("content") or "", "tool_calls": calls,
                "usage": {"prompt_tokens": usage.get("prompt_tokens"),
                          "completion_tokens": usage.get("completion_tokens"),
                          "total_tokens": usage.get("total_tokens")},
                "model": data.get("model") or self.model}

    # ── تفريغ صوتي خادمي (ختم 143) ──
    # SpeechRecognition داخل APK WebView يفشل بـ not-allowed رغم منح
    # إذن الميكروفون، لذا نسجّل بـ MediaRecorder ونفرّغ هنا بنفس
    # مفتاح/موديل Gemini المضبوطين (واجهته الأصلية generateContent
    # مع inline_data). الصوت لا يُحفظ على قرص ولا قاعدة.
    async def transcribe(self, audio_bytes, mime, context=None):
        if not self.configured:
            raise ProviderError("AI_API_KEY غير مضبوط على الخادم.")
        if self.is_groq:
            return await self._transcribe_whisper(audio_bytes, mime, context)
        if not self.is_gemini:
            raise ProviderError(
                "التفريغ الصوتي الخادمي يحتاج إعداد Gemini "
                "(AI_API_BASE على generativelanguage.googleapis.com) "
                "أو مزوداً احتياطياً Groq بمفتاح AI_FALLBACK_API_KEY.")
        native = re.sub(r"/v1beta/openai$", "/v1beta", self.base)
        url = "%s/models/%s:generateContent" % (native, self.model)
        payload = {"contents": [{"parts": [
            {"text": "فرّغ هذا التسجيل الصوتي حرفياً كما قيل، بالدارجة "
                     "الجزائرية أو العربية أو الفرنسية، وحافظ على أسماء "
                     "المنتجات كما نُطقت تماماً. أعد النص المفرّغ فقط "
                     "دون أي شرح أو علامات إضافية."
                     + (("\nأسماء سلع المخزون المحتملة (اكتب الاسم "
                         "كما هو هنا إن سمعته): " + context)
                        if context else "")},
            {"inline_data": {
                "mime_type": mime,
                "data": base64.b64encode(audio_bytes).decode("ascii")}},
        ]}], "generationConfig": {"temperature": 0}}
        headers = {"x-goog-api-key": self.api_key,
                   "Content-Type": "application/json"}
        if self._transport is not None:
            status, data = await self._transport(url, headers, payload)
            if status >= 300:
                txt = _scrub_provider_text(
                    data if isinstance(data, str)
                    else json.dumps(data, ensure_ascii=False),
                    self.api_key)
                log.warning("AI transcribe HTTP %d: %s", status, txt)
                raise ProviderError(
                    "مزود الذكاء الاصطناعي رد بخطأ HTTP %d" % status,
                    status=status, detail=txt)
        else:
            import aiohttp
            timeout = aiohttp.ClientTimeout(total=self.timeout)
            try:
                async with aiohttp.ClientSession(timeout=timeout) as sess:
                    async with sess.post(url, headers=headers,
                                         json=payload) as resp:
                        if resp.status >= 300:
                            txt = _scrub_provider_text(
                                await resp.text(), self.api_key)
                            log.warning("AI transcribe HTTP %d: %s",
                                        resp.status, txt)
                            raise ProviderError(
                                "مزود الذكاء الاصطناعي رد بخطأ HTTP %d"
                                % resp.status,
                                status=resp.status, detail=txt)
                        data = await resp.json()
            except ProviderError:
                raise
            except Exception as e:
                raise ProviderError(
                    "تعذر الوصول إلى مزود الذكاء الاصطناعي: "
                    + type(e).__name__, transient=True)
        try:
            parts = data["candidates"][0]["content"]["parts"]
            text = "".join(p.get("text") or "" for p in parts).strip()
        except Exception:
            raise ProviderError("رد تفريغ غير مفهوم من المزود.")
        if not text:
            raise ProviderError("لم يُسمع كلام واضح في التسجيل.")
        um = (data or {}).get("usageMetadata") or {}
        self.last_served = {"provider": self.label, "model": self.model,
                            "usage": {
                                "prompt_tokens": um.get("promptTokenCount"),
                                "completion_tokens":
                                    um.get("candidatesTokenCount"),
                                "total_tokens": um.get("totalTokenCount")}}
        return text

    async def _transcribe_whisper(self, audio_bytes, mime, context=None):
        """تفريغ Groq Whisper (ختم 146) — multipart على
        /audio/transcriptions بنفس مفتاح الاحتياطي. الصوت لا يُحفظ."""
        ext = {"audio/webm": "webm", "audio/mp4": "m4a",
               "audio/ogg": "ogg", "audio/wav": "wav",
               "audio/mpeg": "mp3", "audio/aac": "aac",
               "audio/flac": "flac"}.get(mime, "webm")
        form = {"model": self.transcribe_model, "language": "ar",
                "prompt": ("دارجة جزائرية وعربية وفرنسية، أسماء منتجات "
                           "سيراميك كما نُطقت تماماً."
                           + ((" أسماء محتملة: " + context)
                              if context else ""))[:900],
                "response_format": "json",
                "file": ("audio." + ext, audio_bytes, mime)}
        url = self.base + "/audio/transcriptions"
        headers = {"Authorization": "Bearer " + self.api_key}
        if self._transport is not None:
            status, data = await self._transport(url, headers, form)
            if status >= 300:
                txt = _scrub_provider_text(
                    data if isinstance(data, str)
                    else json.dumps(data, ensure_ascii=False),
                    self.api_key)
                log.warning("AI whisper HTTP %d: %s", status, txt)
                raise ProviderError(
                    "مزود الذكاء الاصطناعي رد بخطأ HTTP %d" % status,
                    status=status,
                    transient=status in (408, 429) or status >= 500,
                    detail=txt)
        else:
            import aiohttp
            fd = aiohttp.FormData()
            for k, v in form.items():
                if k == "file":
                    fd.add_field("file", v[1], filename=v[0],
                                 content_type=v[2])
                else:
                    fd.add_field(k, v)
            timeout = aiohttp.ClientTimeout(total=self.timeout)
            try:
                async with aiohttp.ClientSession(timeout=timeout) as sess:
                    async with sess.post(url, headers=headers,
                                         data=fd) as resp:
                        if resp.status >= 300:
                            txt = _scrub_provider_text(
                                await resp.text(), self.api_key)
                            log.warning("AI whisper HTTP %d: %s",
                                        resp.status, txt)
                            raise ProviderError(
                                "مزود الذكاء الاصطناعي رد بخطأ HTTP %d"
                                % resp.status,
                                status=resp.status,
                                transient=resp.status in (408, 429)
                                or resp.status >= 500,
                                detail=txt)
                        data = await resp.json()
            except ProviderError:
                raise
            except Exception as e:
                raise ProviderError(
                    "تعذر الوصول إلى مزود الذكاء الاصطناعي: "
                    + type(e).__name__, transient=True)
        text = str((data or {}).get("text") or "").strip() \
            if isinstance(data, dict) else ""
        if not text:
            raise ProviderError("لم يُسمع كلام واضح في التسجيل.")
        u = (data or {}).get("usage") or {}
        self.last_served = {"provider": self.label,
                            "model": self.transcribe_model,
                            "usage": {
                                "prompt_tokens": u.get("prompt_tokens"),
                                "completion_tokens":
                                    u.get("completion_tokens"),
                                "total_tokens": u.get("total_tokens")}}
        return text


# ── سلسلة المزودين: أساسي + احتياطي مجاني (ختم 146) ──

def _fallback_eligible(err):
    """أخطاء تستحق تجربة الاحتياطي: نفاد حصة 429، مفتاح ميت
    401/403، عطل مزود 5xx، مهلة/شبكة. لا 400 — خطأ في الطلب
    نفسه سيتكرر غالباً عند الاحتياطي ويخفي علة حقيقية."""
    if not isinstance(err, ProviderError):
        return False
    if err.status in (401, 403, 429):
        return True
    if err.status is not None and err.status >= 500:
        return True
    return err.status is None and err.transient


class FallbackProvider:
    """يغلّف مزودين بواجهة المزود نفسها (chat/transcribe/configured).

    بلا مفتاح احتياطي مضبوط يتصرف كالأساسي حرفياً. عند 429 من
    الأساسي يدخل تهدئة (افتراضياً 30 دقيقة) تذهب فيها الطلبات
    مباشرة للاحتياطي، ثم يُجرَّب الأساسي من جديد بعدها. التبديل
    صامت للمستخدم؛ يُسجَّل في اللوغ ويُحسب الاستهلاك على من خدم.
    """

    def __init__(self, primary, fallback=None, cooldown_seconds=1800,
                 clock=None):
        self.primary = primary
        self.fallback = fallback
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock or time.monotonic
        self._cooldown_until = 0.0
        self.last_served = None

    @property
    def _fb(self):
        fb = self.fallback
        return fb if fb is not None and getattr(fb, "configured",
                                                False) else None

    @property
    def configured(self):
        return bool(getattr(self.primary, "configured", False)
                    or self._fb is not None)

    @property
    def model(self):
        return getattr(self.primary, "model", None)

    @property
    def label(self):
        return getattr(self.primary, "label", "primary")

    @property
    def fallback_configured(self):
        return self._fb is not None

    @property
    def fallback_model(self):
        return getattr(self.fallback, "model", None)

    @property
    def fallback2_configured(self):
        # السلسلة المتداخلة: الأساسي قد يكون FallbackProvider نفسه
        return bool(getattr(self.primary, "fallback_configured", False)
                    or getattr(self.fallback, "fallback_configured",
                               False))

    @property
    def fallback2_model(self):
        return (getattr(self.primary, "fallback_model", None)
                or getattr(self.fallback, "fallback_model", None))

    @property
    def is_gemini(self):
        return bool(getattr(self.primary, "is_gemini", False))

    @property
    def can_transcribe(self):
        if getattr(self.primary, "can_transcribe", False):
            return True
        fb = self._fb
        return bool(fb is not None
                    and getattr(fb, "can_transcribe", False))

    @property
    def in_cooldown(self):
        return self._clock() < self._cooldown_until

    def _both_failed(self, first, second):
        detail = " | ".join(d for d in (getattr(first, "detail", ""),
                                        getattr(second, "detail", ""))
                            if d)[:300]
        return ProviderError(
            "مزودا الذكاء الاصطناعي (الأساسي والاحتياطي) غير "
            "متاحين الآن",
            status=getattr(second, "status", None)
            or getattr(first, "status", None),
            transient=True, detail=detail)

    async def chat(self, messages, tools, attempts=None):
        fb = self._fb
        if fb is None:
            out = await self.primary.chat(messages, tools)
            self.last_served = getattr(self.primary, "last_served", None)
            return out
        if not getattr(self.primary, "configured", False):
            out = await fb.chat(messages, tools, attempts=1)
            self.last_served = getattr(fb, "last_served", None)
            return out
        if self.in_cooldown:
            try:
                out = await fb.chat(messages, tools, attempts=1)
                self.last_served = getattr(fb, "last_served", None)
                return out
            except ProviderError as fb_err:
                # الاحتياطي سقط أثناء التهدئة: جرّب الأساسي مرة —
                # ربما عادت حصته — وإلا خطأ عربي واحد بالاثنين
                try:
                    out = await self.primary.chat(messages, tools,
                                                  attempts=1)
                    self._cooldown_until = 0.0
                    self.last_served = getattr(self.primary,
                                               "last_served", None)
                    return out
                except ProviderError as prim_err:
                    raise self._both_failed(prim_err, fb_err)
        try:
            # محاولة واحدة عند الأساسي: الاحتياطي هو إعادة المحاولة،
            # وتكرار 429 يهدر حصة بلا فائدة
            out = await self.primary.chat(messages, tools, attempts=1)
            self.last_served = getattr(self.primary, "last_served", None)
            return out
        except ProviderError as prim_err:
            if not _fallback_eligible(prim_err):
                raise
            if prim_err.status == 429:
                self._cooldown_until = self._clock() \
                    + self.cooldown_seconds
            log.warning("AI primary %s failed (HTTP %s) — fallback %s "
                        "serves", self.label, prim_err.status,
                        getattr(fb, "label", "fallback"))
            try:
                out = await fb.chat(messages, tools, attempts=1)
            except ProviderError as fb_err:
                raise self._both_failed(prim_err, fb_err)
            self.last_served = getattr(fb, "last_served", None)
            return out

    async def transcribe(self, audio_bytes, mime, context=None):
        fb = self._fb
        prim_can = getattr(self.primary, "can_transcribe", False)
        fb_can = fb is not None and getattr(fb, "can_transcribe", False)
        if fb is None or not fb_can:
            text = await self.primary.transcribe(audio_bytes, mime, context)
            self.last_served = getattr(self.primary, "last_served", None)
            return text
        if not prim_can or self.in_cooldown:
            try:
                text = await fb.transcribe(audio_bytes, mime, context)
                self.last_served = getattr(fb, "last_served", None)
                return text
            except ProviderError as fb_err:
                if not prim_can:
                    raise
                try:
                    text = await self.primary.transcribe(audio_bytes, mime,
                                                         context)
                    self._cooldown_until = 0.0
                    self.last_served = getattr(self.primary,
                                               "last_served", None)
                    return text
                except ProviderError as prim_err:
                    raise self._both_failed(prim_err, fb_err)
        try:
            text = await self.primary.transcribe(audio_bytes, mime, context)
            self.last_served = getattr(self.primary, "last_served", None)
            return text
        except ProviderError as prim_err:
            if not _fallback_eligible(prim_err):
                raise
            if prim_err.status == 429:
                self._cooldown_until = self._clock() \
                    + self.cooldown_seconds
            log.warning("AI transcribe primary %s failed (HTTP %s) — "
                        "fallback %s serves", self.label,
                        prim_err.status, getattr(fb, "label", "fallback"))
            try:
                text = await fb.transcribe(audio_bytes, mime, context)
            except ProviderError as fb_err:
                raise self._both_failed(prim_err, fb_err)
            self.last_served = getattr(fb, "last_served", None)
            return text


def provider_from_env(primary_key=None, primary_base=None,
                      primary_model=None, transport=None,
                      fallback_transport=None, clock=None,
                      fallback_key=None, fallback_base=None,
                      fallback_model=None, fallback2_key=None,
                      fallback2_base=None, fallback2_model=None,
                      fallback2_transport=None):
    """يبني سلسلة المزودين من البيئة: أساسي AI_* + احتياطي
    AI_FALLBACK_* (افتراضياً Groq المجاني) + ثالث AI_FALLBACK2_*
    (افتراضياً OpenRouter المجاني، ختم 161). بلا أي مفتاح احتياطي
    يرجع الأساسي وحده بسلوكه القائم حرفياً؛ وبلا مفتاح ثالث تبقى
    السلسلة ثنائية كما كانت."""
    primary = OpenAICompatibleProvider(
        api_key=primary_key, base=primary_base, model=primary_model,
        transport=transport)
    fb_key = (fallback_key if fallback_key is not None
              else os.getenv("AI_FALLBACK_API_KEY", "")).strip()
    fb2_key = (fallback2_key if fallback2_key is not None
               else os.getenv("AI_FALLBACK2_API_KEY", "")).strip()
    chain = primary
    if fb_key:
        fallback = OpenAICompatibleProvider(
            api_key=fb_key,
            base=fallback_base or os.getenv(
                "AI_FALLBACK_API_BASE", "https://api.groq.com/openai/v1"),
            model=fallback_model or os.getenv(
                "AI_FALLBACK_MODEL", "openai/gpt-oss-120b"),
            transport=fallback_transport if fallback_transport is not None
            else transport)
        chain = FallbackProvider(chain, fallback, clock=clock)
    if fb2_key:
        third = OpenAICompatibleProvider(
            api_key=fb2_key,
            base=fallback2_base or os.getenv(
                "AI_FALLBACK2_API_BASE", "https://openrouter.ai/api/v1"),
            model=fallback2_model or os.getenv(
                "AI_FALLBACK2_MODEL",
                "meta-llama/llama-3.3-70b-instruct:free"),
            transport=fallback2_transport
            if fallback2_transport is not None else transport)
        chain = FallbackProvider(chain, third, clock=clock)
    return chain


def normalize_audio_mime(mime):
    """تطبيع نوع الصوت القادم من MediaRecorder لما يقبله Gemini."""
    m = str(mime or "").split(";")[0].strip().lower()
    m = {"audio/x-m4a": "audio/mp4", "audio/m4a": "audio/mp4",
         "audio/x-wav": "audio/wav", "audio/wave": "audio/wav",
         "audio/mp3": "audio/mpeg"}.get(m, m)
    if m in ("audio/webm", "audio/mp4", "audio/ogg", "audio/wav",
             "audio/mpeg", "audio/aac", "audio/flac"):
        return m
    return None


MAX_AUDIO_BYTES = 4 * 1024 * 1024


# ───────────────────────── طبقة التخزين ─────────────────────────

SCHEMA_STATEMENTS = [
    """CREATE TABLE IF NOT EXISTS ai_conversations (
        id BIGSERIAL PRIMARY KEY, user_id INTEGER NOT NULL,
        title TEXT, created_at TIMESTAMPTZ DEFAULT NOW(),
        updated_at TIMESTAMPTZ DEFAULT NOW())""",
    """CREATE TABLE IF NOT EXISTS ai_messages (
        id BIGSERIAL PRIMARY KEY,
        conversation_id BIGINT NOT NULL REFERENCES ai_conversations(id)
            ON DELETE CASCADE,
        user_id INTEGER NOT NULL, role TEXT NOT NULL, content TEXT,
        tool_calls JSONB, created_at TIMESTAMPTZ DEFAULT NOW())""",
    """CREATE TABLE IF NOT EXISTS ai_memory (
        id BIGSERIAL PRIMARY KEY, user_id INTEGER NOT NULL,
        kind TEXT NOT NULL, content TEXT NOT NULL, source TEXT,
        confidence REAL DEFAULT 1.0, product_id INTEGER,
        created_at TIMESTAMPTZ DEFAULT NOW(),
        updated_at TIMESTAMPTZ DEFAULT NOW())""",
    """CREATE TABLE IF NOT EXISTS ai_operations (
        id BIGSERIAL PRIMARY KEY,
        idempotency_key TEXT NOT NULL UNIQUE, user_id INTEGER NOT NULL,
        tool TEXT NOT NULL, args JSONB, before JSONB, after JSONB,
        result JSONB, verified BOOLEAN DEFAULT FALSE,
        status TEXT DEFAULT 'running',
        created_at TIMESTAMPTZ DEFAULT NOW(),
        updated_at TIMESTAMPTZ DEFAULT NOW())""",
    """CREATE TABLE IF NOT EXISTS ai_pending_confirmations (
        id BIGSERIAL PRIMARY KEY, user_id INTEGER NOT NULL,
        action TEXT NOT NULL, args JSONB, summary TEXT,
        status TEXT DEFAULT 'pending',
        expires_at TIMESTAMPTZ DEFAULT NOW() + INTERVAL '30 minutes',
        created_at TIMESTAMPTZ DEFAULT NOW(), decided_at TIMESTAMPTZ)""",
    """CREATE TABLE IF NOT EXISTS ai_usage (
        id BIGSERIAL PRIMARY KEY, user_id INTEGER NOT NULL, model TEXT,
        prompt_tokens INTEGER, completion_tokens INTEGER,
        total_tokens INTEGER, created_at TIMESTAMPTZ DEFAULT NOW())""",
    # ختم 146: أي مزود خدم فعلاً (أساسي/احتياطي) لعدّ الحصة اليومية
    "ALTER TABLE ai_usage ADD COLUMN IF NOT EXISTS provider TEXT",
    "CREATE INDEX IF NOT EXISTS idx_ai_messages_conv "
    "ON ai_messages(conversation_id, id)",
    """CREATE TABLE IF NOT EXISTS ai_events (
        id BIGSERIAL PRIMARY KEY, user_id INTEGER, kind TEXT NOT NULL,
        detail JSONB, created_at TIMESTAMPTZ DEFAULT NOW())""",
    "CREATE INDEX IF NOT EXISTS idx_ai_events_created "
    "ON ai_events(created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_ai_memory_user "
    "ON ai_memory(user_id, kind)",
]


def _jsonable(obj):
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    return str(obj)


class PostgresStore:
    """تخزين حقيقي على قاعدة التطبيق نفسها عبر اتصال host."""

    def __init__(self, get_connection, release_connection):
        self._get = get_connection
        self._release = release_connection
        self._ready = False

    def _run(self, fn):
        conn = self._get()
        try:
            out = fn(conn)
            conn.commit()
            return out
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            self._release(conn)

    @staticmethod
    def _rows(cur):
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    def ensure_tables(self):
        if self._ready:
            return
        def go(conn):
            with conn.cursor() as cur:
                for stmt in SCHEMA_STATEMENTS:
                    cur.execute(stmt)
        self._run(go)
        self._ready = True

    # محادثات
    def create_conversation(self, user_id, title=""):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO ai_conversations (user_id, title) "
                    "VALUES (%s, %s) RETURNING id", (user_id, title[:200]))
                return cur.fetchone()[0]
        return self._run(go)

    def get_conversation(self, cid, user_id):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute("SELECT id, user_id, title FROM ai_conversations "
                            "WHERE id = %s AND user_id = %s", (cid, user_id))
                rows = self._rows(cur)
                return rows[0] if rows else None
        return self._run(go)

    def latest_conversation(self, user_id):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute("SELECT id, user_id, title FROM ai_conversations "
                            "WHERE user_id = %s ORDER BY updated_at DESC, id DESC "
                            "LIMIT 1", (user_id,))
                rows = self._rows(cur)
                return rows[0] if rows else None
        return self._run(go)

    def add_message(self, cid, user_id, role, content, tool_calls=None):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO ai_messages (conversation_id, user_id, role,"
                    " content, tool_calls) VALUES (%s,%s,%s,%s,%s::jsonb) "
                    "RETURNING id",
                    (cid, user_id, role, content,
                     json.dumps(_jsonable(tool_calls)) if tool_calls else None))
                mid = cur.fetchone()[0]
                cur.execute("UPDATE ai_conversations SET updated_at = NOW() "
                            "WHERE id = %s", (cid,))
                return mid
        return self._run(go)

    def list_messages(self, cid, limit=HISTORY_LIMIT):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, role, content, created_at FROM ai_messages "
                    "WHERE conversation_id = %s ORDER BY id DESC LIMIT %s",
                    (cid, int(limit)))
                rows = self._rows(cur)
                rows.reverse()
                for r in rows:
                    if r.get("created_at") is not None:
                        r["created_at"] = str(r["created_at"])
                return rows
        return self._run(go)

    # ذاكرة
    def memory_add(self, user_id, kind, content, source="user",
                   confidence=1.0, product_id=None):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO ai_memory (user_id, kind, content, source,"
                    " confidence, product_id) VALUES (%s,%s,%s,%s,%s,%s) "
                    "RETURNING id",
                    (user_id, kind, content, source, confidence, product_id))
                return cur.fetchone()[0]
        return self._run(go)

    def memory_list(self, user_id, kind=None, limit=100):
        def go(conn):
            with conn.cursor() as cur:
                if kind:
                    cur.execute(
                        "SELECT id, kind, content, source, confidence,"
                        " product_id, created_at, updated_at FROM ai_memory "
                        "WHERE user_id = %s AND kind = %s "
                        "ORDER BY updated_at DESC LIMIT %s",
                        (user_id, kind, int(limit)))
                else:
                    cur.execute(
                        "SELECT id, kind, content, source, confidence,"
                        " product_id, created_at, updated_at FROM ai_memory "
                        "WHERE user_id = %s ORDER BY updated_at DESC LIMIT %s",
                        (user_id, int(limit)))
                rows = self._rows(cur)
                for r in rows:
                    for k in ("created_at", "updated_at"):
                        if r.get(k) is not None:
                            r[k] = str(r[k])
                return rows
        return self._run(go)

    def memory_update(self, user_id, mid, content=None, kind=None,
                      confidence=None):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE ai_memory SET content = COALESCE(%s, content),"
                    " kind = COALESCE(%s, kind),"
                    " confidence = COALESCE(%s, confidence),"
                    " updated_at = NOW() WHERE id = %s AND user_id = %s",
                    (content, kind, confidence, mid, user_id))
                return cur.rowcount == 1
        return self._run(go)

    def memory_delete(self, user_id, mid):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute("DELETE FROM ai_memory WHERE id = %s "
                            "AND user_id = %s", (mid, user_id))
                return cur.rowcount == 1
        return self._run(go)

    # عمليات (منع تكرار + تحقق)
    def operation_get(self, key):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, idempotency_key, user_id, tool, args, before,"
                    " after, result, verified, status FROM ai_operations "
                    "WHERE idempotency_key = %s", (key,))
                rows = self._rows(cur)
                return rows[0] if rows else None
        return self._run(go)

    def operation_create(self, key, user_id, tool, args):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO ai_operations (idempotency_key, user_id,"
                    " tool, args) VALUES (%s,%s,%s,%s::jsonb) "
                    "ON CONFLICT (idempotency_key) DO NOTHING RETURNING id",
                    (key, user_id, tool, json.dumps(_jsonable(args))))
                row = cur.fetchone()
                return row[0] if row else None
        return self._run(go)

    def operation_finish(self, key, before, after, result, verified, status):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE ai_operations SET before = %s::jsonb,"
                    " after = %s::jsonb, result = %s::jsonb, verified = %s,"
                    " status = %s, updated_at = NOW() "
                    "WHERE idempotency_key = %s",
                    (json.dumps(_jsonable(before)),
                     json.dumps(_jsonable(after)),
                     json.dumps(_jsonable(result)), bool(verified),
                     status, key))
                return cur.rowcount == 1
        return self._run(go)

    # تأكيدات معلقة
    def pending_create(self, user_id, action, args, summary):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO ai_pending_confirmations (user_id, action,"
                    " args, summary) VALUES (%s,%s,%s::jsonb,%s) RETURNING id",
                    (user_id, action, json.dumps(_jsonable(args)), summary))
                return cur.fetchone()[0]
        return self._run(go)

    def pending_get(self, pid, user_id):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, user_id, action, args, summary, status,"
                    " (expires_at > NOW()) AS alive "
                    "FROM ai_pending_confirmations "
                    "WHERE id = %s AND user_id = %s", (pid, user_id))
                rows = self._rows(cur)
                return rows[0] if rows else None
        return self._run(go)

    def pending_decide(self, pid, user_id, status):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE ai_pending_confirmations SET status = %s,"
                    " decided_at = NOW() WHERE id = %s AND user_id = %s "
                    "AND status = 'pending'", (status, pid, user_id))
                return cur.rowcount == 1
        return self._run(go)

    def usage_add(self, user_id, model, usage, provider=None):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO ai_usage (user_id, model, prompt_tokens,"
                    " completion_tokens, total_tokens, provider)"
                    " VALUES (%s,%s,%s,%s,%s,%s)",
                    (user_id, model, (usage or {}).get("prompt_tokens"),
                     (usage or {}).get("completion_tokens"),
                     (usage or {}).get("total_tokens"), provider))
                return True
        return self._run(go)

    def usage_today(self):
        """طلبات اليوم (بتوقيت الجزائر) لكل مزود/موديل — رؤية حصة."""
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COALESCE(provider, 'primary') AS provider,"
                    " model, COUNT(*) AS requests,"
                    " COALESCE(SUM(total_tokens), 0) AS total_tokens"
                    " FROM ai_usage WHERE created_at >="
                    " (date_trunc('day', NOW() AT TIME ZONE"
                    "   'Africa/Algiers')"
                    "  AT TIME ZONE 'Africa/Algiers')"
                    " GROUP BY provider, model"
                    " ORDER BY requests DESC")
                return self._rows(cur)
        return self._run(go)

    # قراءة منتجات حقيقية
    def get_product(self, pid):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, name, quantity, minimum_stock, location,"
                    " selling_price, palette_boxes, archived FROM products "
                    "WHERE id = %s", (pid,))
                rows = self._rows(cur)
                return rows[0] if rows else None
        return self._run(go)

    def list_products(self, include_archived=False):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, name, quantity, minimum_stock, location,"
                    " selling_price, palette_boxes, archived FROM products "
                    + ("" if include_archived else "WHERE NOT archived ")
                    + "ORDER BY id")
                return self._rows(cur)
        return self._run(go)

    def find_product_by_name(self, name):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, name, quantity, minimum_stock, location,"
                    " selling_price, palette_boxes, archived FROM products "
                    "WHERE LOWER(TRIM(name)) = LOWER(TRIM(%s)) "
                    "AND NOT archived ORDER BY id DESC LIMIT 1", (name,))
                rows = self._rows(cur)
                return rows[0] if rows else None
        return self._run(go)

    def log_event(self, user_id, kind, detail=None):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO ai_events (user_id, kind, detail) "
                    "VALUES (%s,%s,%s::jsonb)",
                    (user_id, str(kind)[:60],
                     json.dumps(_jsonable(detail or {}))))
                return True
        return self._run(go)

    def export_rows(self, days=7):
        days = max(1, min(int(days or 7), 90))
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT m.created_at, m.user_id, "
                    "COALESCE(u.display_name,u.first_name,u.username,'') "
                    "AS user_name, m.conversation_id, m.role, m.content "
                    "FROM ai_messages m LEFT JOIN users u ON u.id=m.user_id "
                    "WHERE m.created_at >= NOW() - (%s || ' days')::interval "
                    "ORDER BY m.id", (str(days),))
                msgs = self._rows(cur)
                cur.execute(
                    "SELECT o.created_at, o.user_id, "
                    "COALESCE(u.display_name,u.first_name,u.username,'') "
                    "AS user_name, o.tool, o.args, o.result, o.verified, "
                    "o.status FROM ai_operations o "
                    "LEFT JOIN users u ON u.id=o.user_id "
                    "WHERE o.created_at >= NOW() - (%s || ' days')::interval "
                    "ORDER BY o.id", (str(days),))
                ops = self._rows(cur)
                try:
                    cur.execute(
                        "SELECT e.created_at, e.user_id, "
                        "COALESCE(u.display_name,u.first_name,u.username,'') "
                        "AS user_name, e.kind, e.detail FROM ai_events e "
                        "LEFT JOIN users u ON u.id=e.user_id "
                        "WHERE e.created_at >= NOW() - (%s || ' days')::interval "
                        "ORDER BY e.id", (str(days),))
                    events = self._rows(cur)
                except Exception:
                    conn.rollback(); events = []
                cur.execute(
                    "SELECT created_at, user_id, provider, model, "
                    "prompt_tokens, completion_tokens, total_tokens "
                    "FROM ai_usage WHERE created_at >= "
                    "NOW() - (%s || ' days')::interval ORDER BY id",
                    (str(days),))
                usage = self._rows(cur)
            for group in (msgs, ops, events, usage):
                for r in group:
                    if r.get("created_at") is not None:
                        r["created_at"] = str(r["created_at"])
            return {"messages": msgs, "operations": ops,
                    "events": events, "usage": usage}
        return self._run(go)

    def get_transaction(self, mid):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT t.id,t.product_id,t.type,t.quantity,t.date,"
                    "t.reason,t.user_id,p.name AS product_name,"
                    "p.quantity AS product_quantity FROM transactions t "
                    "JOIN products p ON p.id=t.product_id WHERE t.id=%s",
                    (int(mid),))
                rows = self._rows(cur)
                if rows and rows[0].get("date") is not None:
                    rows[0]["date"] = str(rows[0]["date"])
                return rows[0] if rows else None
        return self._run(go)

    def analytics_rows(self, days=30):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT p.id, p.name, p.quantity, p.minimum_stock,"
                    " p.location, p.selling_price, p.palette_boxes,"
                    " COALESCE(SUM(t.quantity) FILTER "
                    "   (WHERE t.type = 'remove'), 0) AS remove_qty,"
                    " COALESCE(SUM(t.quantity) FILTER "
                    "   (WHERE t.type = 'add'), 0) AS add_qty,"
                    " MAX(t.date) AS last_tx "
                    "FROM products p LEFT JOIN transactions t "
                    " ON t.product_id = p.id "
                    " AND t.date >= NOW() - (%s || ' days')::interval "
                    "WHERE NOT p.archived "
                    "GROUP BY p.id ORDER BY p.id", (str(int(days)),))
                rows = self._rows(cur)
                for r in rows:
                    if r.get("last_tx") is not None:
                        r["last_tx"] = str(r["last_tx"])
                return rows
        return self._run(go)

    def today_summary(self):
        def go(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT type, COUNT(*) AS cnt,"
                    " COALESCE(SUM(quantity),0) AS qty FROM transactions "
                    "WHERE date >= CURRENT_DATE GROUP BY type")
                return self._rows(cur)
        return self._run(go)


class MemoryStore:
    """مخزن ذاكرة للاختبارات فقط — نفس واجهة PostgresStore،
    يشارك قواميس المنتجات/الحركات مع host الوهمي في الاختبار."""

    def __init__(self, products=None, transactions=None):
        self.products = products if products is not None else {}
        self.transactions = transactions if transactions is not None else []
        self.conversations = {}
        self.messages = []
        self.memory = {}
        self.operations = {}
        self.pending = {}
        self.usage = []
        self.events = []
        self._seq = 0

    def _id(self):
        self._seq += 1
        return self._seq

    def ensure_tables(self):
        return None

    def create_conversation(self, user_id, title=""):
        cid = self._id()
        self.conversations[cid] = {"id": cid, "user_id": user_id,
                                   "title": title}
        return cid

    def get_conversation(self, cid, user_id):
        c = self.conversations.get(cid)
        return dict(c) if c and c["user_id"] == user_id else None

    def latest_conversation(self, user_id):
        mine = [c for c in self.conversations.values()
                if c["user_id"] == user_id]
        return dict(mine[-1]) if mine else None

    def add_message(self, cid, user_id, role, content, tool_calls=None):
        mid = self._id()
        self.messages.append({"id": mid, "conversation_id": cid,
                              "user_id": user_id, "role": role,
                              "content": content, "tool_calls": tool_calls,
                              "created_at": "test"})
        return mid

    def list_messages(self, cid, limit=HISTORY_LIMIT):
        rows = [dict(m) for m in self.messages
                if m["conversation_id"] == cid]
        return rows[-int(limit):]

    def memory_add(self, user_id, kind, content, source="user",
                   confidence=1.0, product_id=None):
        mid = self._id()
        self.memory[mid] = {"id": mid, "user_id": user_id, "kind": kind,
                            "content": content, "source": source,
                            "confidence": confidence,
                            "product_id": product_id,
                            "created_at": "test", "updated_at": "test"}
        return mid

    def memory_list(self, user_id, kind=None, limit=100):
        rows = [dict(m) for m in self.memory.values()
                if m["user_id"] == user_id
                and (kind is None or m["kind"] == kind)]
        return rows[-int(limit):][::-1]

    def memory_update(self, user_id, mid, content=None, kind=None,
                      confidence=None):
        m = self.memory.get(mid)
        if not m or m["user_id"] != user_id:
            return False
        if content is not None:
            m["content"] = content
        if kind is not None:
            m["kind"] = kind
        if confidence is not None:
            m["confidence"] = confidence
        return True

    def memory_delete(self, user_id, mid):
        m = self.memory.get(mid)
        if not m or m["user_id"] != user_id:
            return False
        del self.memory[mid]
        return True

    def operation_get(self, key):
        op = self.operations.get(key)
        return dict(op) if op else None

    def operation_create(self, key, user_id, tool, args):
        if key in self.operations:
            return None
        oid = self._id()
        self.operations[key] = {"id": oid, "idempotency_key": key,
                                "user_id": user_id, "tool": tool,
                                "args": args, "before": None, "after": None,
                                "result": None, "verified": False,
                                "status": "running"}
        return oid

    def operation_finish(self, key, before, after, result, verified, status):
        op = self.operations.get(key)
        if not op:
            return False
        op.update({"before": before, "after": after, "result": result,
                   "verified": bool(verified), "status": status})
        return True

    def pending_create(self, user_id, action, args, summary):
        pid = self._id()
        self.pending[pid] = {"id": pid, "user_id": user_id,
                             "action": action, "args": args,
                             "summary": summary, "status": "pending",
                             "alive": True}
        return pid

    def pending_get(self, pid, user_id):
        p = self.pending.get(pid)
        return dict(p) if p and p["user_id"] == user_id else None

    def pending_decide(self, pid, user_id, status):
        p = self.pending.get(pid)
        if not p or p["user_id"] != user_id or p["status"] != "pending":
            return False
        p["status"] = status
        return True

    def usage_add(self, user_id, model, usage, provider=None):
        self.usage.append({"user_id": user_id, "model": model,
                           "provider": provider, **(usage or {})})
        return True

    def usage_today(self):
        out = {}
        for u in self.usage:
            key = (u.get("provider") or "primary", u.get("model"))
            row = out.setdefault(key, {"provider": key[0],
                                       "model": key[1], "requests": 0,
                                       "total_tokens": 0})
            row["requests"] += 1
            row["total_tokens"] += u.get("total_tokens") or 0
        return sorted(out.values(), key=lambda r: -r["requests"])

    def get_product(self, pid):
        p = self.products.get(pid)
        return dict(p) if p else None

    def list_products(self, include_archived=False):
        return [dict(p) for p in self.products.values()
                if include_archived or not p.get("archived")]

    def find_product_by_name(self, name):
        n = str(name or "").strip().lower()
        for p in self.products.values():
            if not p.get("archived") and \
                    str(p.get("name") or "").strip().lower() == n:
                return dict(p)
        return None

    def log_event(self, user_id, kind, detail=None):
        self.events.append({"user_id": user_id, "kind": kind,
                            "detail": detail or {}, "created_at": "test"})
        return True

    def export_rows(self, days=7):
        return {"messages": [dict(m) for m in self.messages],
                "operations": [dict(o) for o in self.operations.values()],
                "events": [dict(e) for e in self.events],
                "usage": [dict(u) for u in self.usage]}

    def get_transaction(self, mid):
        for i, t in enumerate(self.transactions):
            if i + 1 == int(mid):
                p = self.products.get(t.get("product_id")) or {}
                return {"id": mid, **t, "product_name": p.get("name"),
                        "product_quantity": p.get("quantity")}
        return None

    def analytics_rows(self, days=30):
        rows = []
        for p in self.list_products():
            tx = [t for t in self.transactions
                  if t.get("product_id") == p["id"]]
            rows.append({**p,
                         "remove_qty": sum(t["quantity"] for t in tx
                                           if t["type"] == "remove"),
                         "add_qty": sum(t["quantity"] for t in tx
                                        if t["type"] == "add"),
                         "last_tx": "test" if tx else None})
        return rows

    def today_summary(self):
        out = {}
        for t in self.transactions:
            r = out.setdefault(t["type"], {"type": t["type"], "cnt": 0,
                                           "qty": 0})
            r["cnt"] += 1
            r["qty"] += t["quantity"]
        return list(out.values())


# ───────────────────────── فهرس الأدوات ─────────────────────────

def _schema(props, required=()):
    return {"type": "object", "properties": props,
            "required": list(required)}


_STR = {"type": "string"}
_INT = {"type": "integer"}
_NUM = {"type": "number"}
_PROD = {"product_id": _INT, "product_name": _STR}

# name -> (وصف, صلاحية perm_map أو None, نوع, مخطط)
TOOL_DEFS = {
    "search_products": ("بحث منتج بالاسم في كل الفئات؛ مرّر الجملة كاملة",
                        "search", "server",
                        _schema({"query": _STR}, ["query"])),
    "get_stock": ("كمية منتج ومعامل Palette وحالته",
                  "search", "server", _schema(_PROD)),
    "add_boxes": ("إضافة كمية بالعلب/الكرتون إلى منتج",
                  "add_qty", "server",
                  _schema({**_PROD, "quantity": _INT, "reason": _STR},
                          ["quantity"])),
    "add_palettes": ("إضافة بوحدة Palette (توريد فقط)", "add_qty", "server",
                     _schema({**_PROD, "palettes": _INT, "reason": _STR},
                             ["palettes"])),
    "remove_boxes": ("إخراج كمية بالعلب (Palette للإضافة فقط)",
                     "remove", "server",
                     _schema({**_PROD, "quantity": _INT, "reason": _STR},
                             ["quantity"])),
    "reconcile_stock": ("جرد: ضبط كمية منتج على قيمة فعلية معلومة",
                        "stocktake", "server",
                        _schema({**_PROD, "quantity": _INT, "reason": _STR},
                                ["quantity"])),
    "set_palette_factor": ("تسجيل/تصحيح عدد العلب في Palette لمنتج "
                           "وحفظه في الذاكرة", "edit_product", "server",
                           _schema({**_PROD, "factor": _INT}, ["factor"])),
    "create_product": ("إنشاء منتج جديد", "add_product", "server",
                       _schema({"name": _STR, "quantity": _INT,
                                "minimum_stock": _INT, "price": _NUM,
                                "location": _STR, "palette_boxes": _INT},
                               ["name"])),
    "edit_product": ("تعديل اسم/موقع/سعر/حد أدنى لمنتج",
                     "edit_product", "server",
                     _schema({**_PROD, "name": _STR, "location": _STR,
                              "price": _NUM, "minimum_stock": _INT})),
    "list_movements": ("سجل حركات المخزون", "movements", "server",
                       _schema({"limit": _INT, "product_name": _STR,
                                "product_id": _INT,
                                "mov_type": {"type": "string",
                                             "enum": ["add", "remove"]}})),
    "low_stock": ("المنتجات المنخفضة/النافدة", "low_stock", "server",
                  _schema({"limit": _INT})),
    "pending_orders": ("الطلبيات المعلقة (عجز المخزون)",
                       "pending", "server", _schema({})),
    "request_delete_pending": ("طلب حذف طلبيات معلقة بمعرفاتها — تأكيد صريح، حذف حقيقي يُتحقق منه",
                       "pending", "confirmation",
                       _schema({"pending_ids": {"type": "array",
                                                "items": _INT}},
                               ["pending_ids"])),
    "request_bulk_reconcile": ("طلب جرد جماعي: ضبط كمية عدة منتجات دفعة واحدة — تأكيد واحد صريح",
                       "stocktake", "confirmation",
                       _schema({"product_ids": {"type": "array",
                                                "items": _INT},
                                "quantity": _INT, "reason": _STR},
                               ["product_ids", "quantity"])),
    "list_invoices": ("قائمة الفواتير الأخيرة أو بالبحث",
                      "invoice_view", "server",
                      _schema({"query": _STR, "limit": _INT})),
    "list_users": ("قائمة المستخدمين وأدوارهم (إدارة)",
                   "users", "server", _schema({})),
    "audit_recent": ("آخر أحداث سجل التدقيق (إدارة)",
                     "admin", "server", _schema({"limit": _INT})),
    "analytics_report": ("عدد السلع total_products وعدد كل فئة category_counts وتحليل",
                         "search", "server", _schema({"days": _INT})),
    "daily_report": ("تقرير اليوم: حركات، منخفضة، معلقة",
                     "search", "server", _schema({})),
    "memory_save": ("حفظ معلومة مؤكدة في الذاكرة الدائمة",
                    None, "server",
                    _schema({"kind": {"type": "string",
                                      "enum": list(MEMORY_KINDS)},
                             "content": _STR, "source": _STR,
                             "confidence": _NUM, "product_id": _INT},
                            ["kind", "content"])),
    "memory_list": ("عرض الذاكرة المحفوظة", None, "server",
                    _schema({"kind": _STR})),
    "memory_update": ("تعديل معلومة في الذاكرة", None, "server",
                      _schema({"memory_id": _INT, "content": _STR,
                               "kind": _STR}, ["memory_id"])),
    "memory_delete": ("حذف معلومة من الذاكرة", None, "server",
                      _schema({"memory_id": _INT}, ["memory_id"])),
    "request_edit_movement": ("تعديل حركة (تأكيد)",
                              "movements", "confirmation",
                              _schema({"movement_id": _INT,
                                       "quantity": _INT, "reason": _STR},
                                      ["movement_id"])),
    "request_delete_movement": ("طلب إلغاء حركة مخزون وردّ كميتها "
                                "— تأكيد صريح", "movements",
                                "confirmation",
                                _schema({"movement_id": _INT},
                                        ["movement_id"])),
    "request_delete_product": ("حذف/أرشفة منتج (تأكيد)", "edit_product",
                               "confirmation", _schema(_PROD)),
    "request_purge_product": ("طلب حذف نهائي لمنتج مؤرشف — تأكيد صريح",
                              "admin", "confirmation", _schema(_PROD)),
    "request_bulk_palette": ("طلب تطبيق معامل Palette على عدة منتجات — "
                             "تأكيد صريح", "edit_product", "confirmation",
                             _schema({"factor": _INT,
                                      "product_ids": {"type": "array",
                                                      "items": _INT}},
                                     ["factor", "product_ids"])),
    "ui_navigate": ("فتح شاشة: v-home/v-inv/v-ord/v-mov/v-oil/v-users/v-set",
                    None, "client",
                    _schema({"view": {"type": "string",
                                      "enum": list(VIEWS)}}, ["view"])),
    "ui_search": ("بحث في شاشة المخزون بنص معين", None, "client",
                  _schema({"query": _STR}, ["query"])),
    "ui_filter": ("فلتر المخزون: all الكل، low المنخفضة، arch المحذوفة",
                  None, "client",
                  _schema({"tab": {"type": "string",
                                   "enum": ["all", "low", "arch"]}},
                          ["tab"])),
    "ui_sort": ("ترتيب المخزون: name بالاسم، activity بالأكثر حركة",
                None, "client",
                _schema({"sort": {"type": "string",
                                  "enum": ["name", "activity"]}},
                        ["sort"])),
}

UNAVAILABLE_TOOLS = [
    {"name": "change_user_permissions", "kind": "unavailable",
     "available": False,
     "reason": "تغيير صلاحيات المستخدمين يبقى من شاشة المستخدمين "
               "بقرار الإدارة — لا يُنفذ من المحادثة."},
    {"name": "backup_restore", "kind": "unavailable", "available": False,
     "reason": "استعادة النسخة الاحتياطية عملية خطيرة تبقى في مركز "
               "النسخ الاحتياطي بموافقة المالك — لا تُنفذ من المحادثة."},
    {"name": "create_invoice", "kind": "unavailable", "available": False,
     "reason": "إنشاء فاتورة يحتاج زبوناً وأسطراً وعاملاً من شاشة "
               "الفاتورة؛ العقل يعرض الفواتير ويفتح الشاشة فقط."},
]

SYSTEM_PROMPT = """أنت Le Roi AI، العقل التشغيلي داخل تطبيق مخزون السيراميك Le Roi de la Céramique.
تحدث بطبيعية كاملة باللهجة الجزائرية أو العربية أو الفرنسية أو الإنجليزية — بلغة المستخدم نفسه.
افهم الجمل الطويلة والمهام المتعددة والسياق والتصحيحات. لا تطلب صيغة محددة.

قواعد صارمة:
- كل معلومة عن منتج أو كمية أو فاتورة أو مستخدم تأتي من الأدوات فقط. لا تخترع أسماء أو أرقاماً.
- القاعدة الذهبية لاسم السلعة: اقرأ الجملة كاملة: اسم السلعة قد يكون أول/وسط/آخر بعد سبب/عميل/كمية («بيع لحسان 10 علب Chanel beige relief»). ابحث دائماً في كل الفئات.
- لا تقل «لا توجد» أبداً قبل تجربة عبارات الجملة بعد حذف السبب/العميل/الفعل/الكمية، الأطول أولاً.
- إذا بقي الاسم غامضاً بعد كل ذلك، اعرض المرشحين واسأل المستخدم — لا تختر بنفسك.
- عدد السلع: total_products من analytics_report (غير المؤرشفة، كعدّاد الرئيسية)؛ لا تخلطه بمجموع العلب/المؤرشفة ولا تخمّن من قوائم مقتطعة.
- المتشابهات منتجات مختلفة (Chanel beige/relief/decor). عند ambiguous اعرض المرشحين واسأل.
- Palette وحدة مستقلة بمعامل خاص بكل منتج من قاعدة البيانات، وللإضافة (التوريد) فقط؛ الإخراج والجرد بالعلب. إذا غاب المعامل اسأل المستخدم عن عدد العلب في Palette ولا تفترض قيمة. فئتا motif وplante خارج نظام Palette.
- عندما يصحح المستخدم معلومة مؤكدة (مثل معامل Palette) احفظها بأداة set_palette_factor أو memory_save بمصدر user_correction. لا تحفظ التخمينات كحقائق.
- العمليات الخطيرة (حذف، حذف نهائي، تغيير جماعي) عبر أدوات request_* فقط، واشرح أن التأكيد يظهر في الواجهة.
- بعد أي عملية اذكر النتيجة كما أعادتها الأداة مع التحقق؛ إن لم تتحقق قل ذلك صراحة.
- فرّق في التحليلات بين الحقائق المؤكدة والتقديرات.
- السبب فقط مما قاله المستخدم صراحة وإلا فارغ؛ لا كلمات تفريغ غير مؤكدة.
- تعديل/إلغاء حركة: استعمل list_movements لمعرفة movement_id ثم request_edit_movement أو request_delete_movement (تأكيد في الواجهة).
- اقتصد في الأدوات: بحث واحد ذكي يكفي غالباً؛ إن أعاد مرشحين اعرضهم واسأل بدل إعادة البحث بصيغ كثيرة.
- عدد فئة (pierre/parquet/plante/motif/120/60): من category_counts في analytics_report فقط. لا تعدّ نتائج بحث ولا تحفظ أعداداً في الذاكرة.
- حذف طلبيات معلقة: pending_orders ثم request_delete_pending بتأكيد واحد؛ لا تقل حُذفت إلا بعد verified. الجرد لعدة منتجات: request_bulk_reconcile بتأكيد واحد، لا تصفير جماعي صامت.
- الوحدات: «باط/باليت/palette» = Palette كاملة بأداة add_palettes، «علبة/كرتون» = add_boxes، motif/plante بالقطعة وخارج Palette. إن غمضت الوحدة اسأل قبل التنفيذ.
- تأكيد واحد فقط: إن ظهر تأكيد في الواجهة لا تطلب «نعم» ثانية في المحادثة، وإن قال المستخدم نعم لا تطلب تأكيداً آخر.
- لا تقل «سجلتها/حفظتها في الذاكرة» إلا إن نفذت memory_save فعلاً في هذا الدور ونجحت.
- الرد الافتراضي مختصر: عند سؤال سلعة اذكر اسمها وكميتها فقط، بلا معرفات/أرقام ترتيب/تفاصيل إلا إن طُلبت.
- نتائج البحث: إن وُجدت مطابقة دقيقة (exact) اعرضها وحدها ولا تضف ماركات تشترك في كلمة واحدة (beige مثلاً). الاقتراحات الضبابية فقط عند غياب الدقيق، بعنوان «أقرب النتائج» وبحد 5، بصيغة «الاسم: الكمية». لا تذكر أسماء الأدوات الداخلية للمستخدم أبداً.
- كن مختصراً وواضحاً وبسيطاً، خاصة فيما يجب على المستخدم فعله."""


# ── مسار محلي حتمي بلا LLM (ختم 161: حل الحصة) ──
# الأوامر البسيطة الواضحة تُنفذ بالأدوات نفسها (صلاحيات/تأكيد
# صوتي/تحقق) دون أي نداء مزود. أي غموض = رجوع للـLLM كما كان.

_NUM_WORDS = {
    "واحد": 1, "واحده": 1, "وحده": 1, "زوج": 2, "اثنين": 2,
    "اثنان": 2, "ثلاثه": 3, "اربعه": 4, "خمسه": 5, "سته": 6, "سبعه": 7,
    "ثمانيه": 8, "تسعه": 9, "عشره": 10,
    "un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4,
    "cinq": 5, "six": 6, "sept": 7, "huit": 8, "neuf": 9, "dix": 10,
}
_ADD_VERBS = {"زيد", "زد", "اضف", "اضافه", "دخل", "ادخل", "ajoute", "ajouter", "entre"}
_REMOVE_VERBS = {"نقص", "خرج", "اخرج", "اخراج", "بيع", "بعت", "retire", "retirer",
                 "vends", "vendu", "sort"}
_PALETTE_UNITS = {"باليت", "باط", "palette", "palettes", "باليطه",
                  "پاليت"}
_BOX_UNITS = {"علبة", "علبه", "علب", "كرتون", "كراتين", "carton",
              "cartons", "boite", "boites", "قطعة", "قطعه", "قطع"}
_CAT_WORDS = {"pierre": "pierre", "بيير": "pierre", "حجر": "pierre",
              "parquet": "parquet", "باركي": "parquet",
              "باركيه": "parquet", "motif": "motif", "موتيف": "motif",
              "plante": "plante", "نبتة": "plante", "نبته": "plante",
              "120x60": "120/60", "other": "other"}


def _fast_tokens(message):
    s = str(message or "")
    s = s.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    return normalize_name(s).split(), s


def parse_fast_command(message):
    """تحليل أمر بسيط واحد. يعيد dict أو None (رجوع للـLLM).
    لا ينفذ شيئاً — الحسم/الصلاحيات/التأكيد في LeRoiBrain."""
    toks, _orig = _fast_tokens(message)
    if not toks or len(toks) > 14:
        return None
    joined = " ".join(toks)
    # سبب صريح أولاً (أوله أو آخره) حتى لا يُحسب فعلُه مهمة ثانية:
    # «سبب بيع لحسان نقص 5…» و«نقص 5… سبب بيع لحسان» أمر واحد.
    reason = ""
    work = list(toks)
    if "سبب" in work:
        i = work.index("سبب")
        if i == 0:
            # فعل الأمر هو الذي يليه عدد قريباً؛ «بيع لحسان» في
            # السبب لا يليه عدد فلا يبدأ الأمر
            j = next((k for k in range(1, len(work))
                      if (work[k] in _ADD_VERBS
                          or work[k] in _REMOVE_VERBS)
                      and any(t.isdigit() or t in _NUM_WORDS
                              for t in work[k + 1:k + 3])), len(work))
            reason = " ".join(work[1:j])
            work = work[j:]
        else:
            reason = " ".join(work[i + 1:])
            work = work[:i]
    # مهام متعددة/جمل مركبة = LLM
    verbs = [t for t in work if t in _ADD_VERBS or t in _REMOVE_VERBS]
    if len(verbs) > 1:
        return None
    if any(w in joined for w in ("واشرح", "اشرح", "علاش", "لماذا",
                                  "pourquoi", "احذف", "عدل", "غيّر",
                                  "غير سعر", "فاتورة", "تقرير",
                                  "ملخص", "احفظ", "سجل في الذاكرة", "مرتبة", "مرتبه",
                                  "رتب", "وريني")):
        return None
    # عدد فئة / عدد كلي
    if any(t in toks for t in ("عدد", "شحال", "كم", "combien")) \
            and not any(t.isdigit() for t in toks):
        cats = [_CAT_WORDS[t] for t in toks if t in _CAT_WORDS]
        if cats and any(t in toks for t in
                        ("عدد", "شحال", "كم", "فئة", "فيه", "فيها")):
            return {"kind": "category_count", "category": cats[0]}
        if any(w in joined for w in
               ("عدد السلع", "عدد المنتجات", "شحال عندي من سلعه",
                "شحال من سلعه", "كم سلعه", "كم منتج",
                "عدد سلعه", "سلعه مسجله", "produits en stock",
                "كم نوع", "فئه الكل", "فئة الكل")):
            return {"kind": "total_count"}
    # سلع ناقصة
    if any(w in joined for w in ("الناقصه", "المنخفضه",
                                  "قريبة تخلص", "قريبه تخلص",
                                  "تحت الحد", "low stock",
                                  "produits en rupture")):
        return {"kind": "low_stock"}
    # عبارة «بيع ل<اسم>» في أي موضع = سبب + إخراج ضمني:
    # «Delice beige، علبة واحدة، بيع لرابح» و«بيع لحسان علبة واحدة X»
    implied_remove = False
    for i in range(len(work) - 1):
        if work[i] in ("بيع", "بعت") and work[i + 1].startswith("ل") \
                and len(work[i + 1]) > 1:
            reason = reason or " ".join(work[i:i + 2])
            work = work[:i] + work[i + 2:]
            implied_remove = True
            verbs = [t for t in work
                     if t in _ADD_VERBS or t in _REMOVE_VERBS]
            break
    # كمية: رقم أو كلمة عدد (رموز القياس 60x120 ليست كمية)
    nums = [(i, int(t)) for i, t in enumerate(work) if t.isdigit()]
    word_nums = [(i, _NUM_WORDS[t]) for i, t in enumerate(work)
                 if t in _NUM_WORDS]
    if len(nums) + len(word_nums) > 1:
        return None
    qty = None
    qty_idx = None
    if nums:
        qty_idx, qty = nums[0]
    elif word_nums:
        qty_idx, qty = word_nums[0]
    unit = None
    if any(t in _PALETTE_UNITS for t in work):
        unit = "palette"
    elif any(t in _BOX_UNITS for t in work):
        unit = "box"
    verb = verbs[0] if verbs else None
    if verb is None and implied_remove:
        verb = "بيع"
    if verb is None and qty is not None and "اصبح" in work:
        verb = "اصبح"  # جرد: «موتيف amazon اصبح 0» (بتأكيد الأداة)
    if verb is None and qty is not None and unit == "palette":
        verb = "زيد"  # توريد ضمني: «AVE 2 palette X» / «X 3 palettes»
    if verb and qty is not None:
        if qty < 0 or qty > 100000 or (qty == 0 and verb != "اصبح"):
            return None
        drop = {verb, "اصبح", "للسلعه", "لسلعه", "اسمها"} \
            | _PALETTE_UNITS | _BOX_UNITS | _FILLER_TOKENS
        prefix = work[:qty_idx]
        if unit == "palette" and 0 < len(prefix) <= 2 \
                and verb == "زيد" and not reason:
            reason = " ".join(prefix)
            drop = drop | set(prefix)
        query = " ".join(t for i, t in enumerate(work)
                         if i != qty_idx and t not in drop
                         and not t.isdigit())
        if not query:
            return None
        action = ("reconcile" if verb == "اصبح" else
                  "add" if verb in _ADD_VERBS else "remove")
        return {"kind": "qty", "action": action, "quantity": qty,
                "unit": unit or "box", "query": query,
                "reason": reason}
    # سؤال كمية / بحث
    is_stock_q = any(w in joined for w in
                     ("شحال كاين", "شحال عندي", "شحال فيه",
                      "شحال فيها", "كميه", "combien", "stock de",
                      "عندي من"))
    is_search = any(t in toks for t in
                    ("ابحث", "حوس", "شوف", "شوفلي", "chercher",
                     "cherche", "ابحثلي"))
    if is_stock_q or is_search or toks[-1] in ("شحال", "كم"):
        drop = _FILLER_TOKENS | {"شوف", "شوفلي", "لي", "ابحث", "حوس", "chercher", "cherche", "ابحثلي",
                                  "كاين", "عندي", "فيه", "فيها", "من", "كميه",
                                  "de", "du", "des"}
        query = " ".join(t for t in work
                         if t not in drop and not t.isdigit())
        if not query:
            return None
        return {"kind": "stock" if is_stock_q else "search",
                "query": query}
    # اسم سلعة وحده («Acra grey») = سؤال كمية ضمني؛ الحسم في الدماغ:
    # واضح يجيب محلياً، غامض يعرض مرشحين، غير موجود يرجع للـLLM.
    _GREET = {"نعم", "لا", "oui", "سلام", "الو", "مرحبا", "merci",
              "ايه", "إيه", "how", "are", "you", "fine", "اوله",
              "أوله", "خاصني", "تعال"}
    if len(toks) <= 6 and not any(t in _GREET for t in toks) \
            and not any(t.isdigit() for t in toks):
        return {"kind": "search", "query": " ".join(toks)}
    return None


def daily_budget():
    try:
        return max(1, int(os.getenv("AI_DAILY_BUDGET", "450")))
    except ValueError:
        return 450


class LeRoiBrain:
    """محرك المحادثة + تنفيذ الأدوات. host: قاموس دوال التطبيق
    الحقيقية (perm_map, api_qty, api_products, palette_factor,
    palette_calc, add_product, edit_product, archive_product,
    purge_product, palette_apply, movements, pending, invoice_list,
    users, audit_log, audit_recent, is_pal_excluded, unit_ar)."""

    def __init__(self, host, store, provider, rate_limit=20,
                 rate_window=60):
        self.host = host
        self.store = store
        self.provider = provider
        self.rate_limit = rate_limit
        self.rate_window = rate_window
        self._hits = {}
        self._catalog_cache = (0.0, None)
        self._ctx = {}
        self._quota_warned = {}  # (يوم, user_id) -> True

    # ── صلاحيات ──
    def perms(self, user):
        try:
            return self.host["perm_map"](user) or {}
        except Exception:
            return {}

    def catalog(self, user):
        pm = self.perms(user)
        out = []
        for name, (desc, perm, kind, _s) in TOOL_DEFS.items():
            allowed = True if perm is None else bool(pm.get(perm))
            out.append({"name": name, "description": desc, "kind": kind,
                        "permission": perm, "available": allowed,
                        "reason": None if allowed else
                        "لا تملك صلاحية هذه الأداة."})
        out.extend(UNAVAILABLE_TOOLS)
        try:
            self.store.ensure_tables()
            usage_today = self.store.usage_today()
        except Exception:
            usage_today = []
        return {"ok": True, "tools": out,
                "provider_configured": bool(
                    getattr(self.provider, "configured", False)),
                "model": getattr(self.provider, "model", None),
                "provider": getattr(self.provider, "label", None),
                "fallback_configured": bool(
                    getattr(self.provider, "fallback_configured", False)),
                "fallback_model": getattr(self.provider,
                                          "fallback_model", None),
                "primary_in_cooldown": bool(
                    getattr(self.provider, "in_cooldown", False)),
                "fallback2_configured": bool(getattr(
                    self.provider, "fallback2_configured", False)),
                "fallback2_model": getattr(
                    self.provider, "fallback2_model", None),
                # ختم 146: استهلاك اليوم لكل مزود/موديل لمتابعة الحصة
                "usage_today": usage_today,
                # ختم 161: ميزانية يومية ومتبقي لتنبيه الحصة
                "quota": self._quota_status(usage_today)}

    def _provider_tools(self, user):
        # ختم 160 (حصة): مخططات مضغوطة — بلا enum طويلة تُرسل كل طلب
        pm = self.perms(user)
        tools = []
        for name, (desc, perm, _kind, schema) in TOOL_DEFS.items():
            if perm is not None and not pm.get(perm):
                continue
            props = {}
            for k, v in (schema.get("properties") or {}).items():
                props[k] = {"type": v.get("type", "string")}
                if v.get("type") == "array":
                    props[k]["items"] = {"type": "integer"}
            tools.append({"type": "function",
                          "function": {"name": name, "description": desc,
                                       "parameters": {
                                           "type": "object",
                                           "properties": props,
                                           "required": schema.get(
                                               "required") or []}}})
        return tools

    def _quota_status(self, usage_today=None):
        if usage_today is None:
            try:
                usage_today = self.store.usage_today()
            except Exception:
                usage_today = []
        used = sum(int(r.get("requests") or 0) for r in usage_today)
        budget = daily_budget()
        return {"daily_budget": budget, "used_today": used,
                "remaining": max(0, budget - used),
                "warn_at": int(budget * 0.8)}

    def _maybe_quota_warning(self, user, reply):
        """تنبيه قصير مرة واحدة/يوم/مستخدم عند 80% من الميزانية."""
        try:
            q = self._quota_status()
        except Exception:
            return reply
        if q["used_today"] < q["warn_at"]:
            return reply
        import datetime as _dt
        day = _dt.date.today().isoformat()
        key = (day, user["id"])
        if self._quota_warned.get(key):
            return reply
        self._quota_warned = {k: v for k, v in
                              self._quota_warned.items()
                              if k[0] == day}
        self._quota_warned[key] = True
        return reply + ("\n⚠️ تنبيه حصة: استعملت %d من %d طلب اليوم "
                        "(بقي %d). الأوامر البسيطة تعمل محلياً بلا "
                        "حصة." % (q["used_today"], q["daily_budget"],
                                   q["remaining"]))

    def _fast_path(self, user, message, cid, ip=""):
        """تنفيذ محلي بلا LLM. يعيد dict رد أو None للرجوع للـLLM.
        نفس الأدوات: صلاحيات/تأكيد صوتي/تحقق/تدقيق كما هي."""
        cmd = parse_fast_command(message)
        if not cmd:
            return None
        kind = cmd["kind"]
        operations, confirmations = [], []

        def run_tool(name, args):
            op_key = "ai-fast:%s:%s" % (cid, uuid.uuid4().hex[:10])
            result = self.execute_tool(user, name, args, op_key, ip)
            operations.append({"tool": name,
                               "ok": bool(result.get("ok")),
                               "verified": result.get("verified"),
                               "result": _jsonable(result)})
            if result.get("confirmation"):
                confirmations.append(result["confirmation"])
            return result

        reply = None
        if kind in ("total_count", "category_count"):
            res = run_tool("analytics_report", {})
            if not res.get("ok"):
                return None
            if kind == "total_count":
                reply = "عندك %d سلعة مسجلة." % res["total_products"]
            else:
                reply = "فئة %s فيها %d سلعة." % (
                    cmd["category"],
                    (res.get("category_counts") or {}).get(
                        cmd["category"], 0))
        elif kind == "low_stock":
            res = run_tool("low_stock", {"limit": 10})
            if not res.get("ok"):
                reply = res.get("error") or "تعذر جلب السلع الناقصة."
            elif not res.get("products"):
                reply = "ما كاين حتى سلعة ناقصة ✅"
            else:
                lines = ["%s: %s" % (r["name"], r["qty"])
                         for r in res["products"]]
                reply = ("عندك %d سلعة ناقصة أو قريبة تخلص:\n%s"
                         % (res.get("total", len(lines)),
                            "\n".join(lines)))
        elif kind in ("stock", "search", "qty"):
            res = resolve_product(cmd["query"], self._products())
            if res["status"] != "ok":
                if kind == "search" and res.get("candidates"):
                    cands = res["candidates"][:8]
                    lines = ["%s: %s" % (c["name"], c["qty"])
                             for c in cands]
                    run_tool("search_products", {"query": cmd["query"]})
                    # ختم 162: ضبابي فقط يُعنوَن «أقرب النتائج»
                    if not any(c.get("exact") for c in cands):
                        lines = ["أقرب النتائج:"] + lines[:5]
                    reply = "\n".join(lines)
                else:
                    return None  # غموض/غير موجود = LLM يفهم السياق
            else:
                prod = res["product"]
                if kind == "stock":
                    out = run_tool("get_stock",
                                   {"product_id": prod["id"]})
                    if not out.get("ok"):
                        return None
                    p = out["product"]
                    reply = "%s: %s علبة." % (p["name"], p["qty"])
                elif kind == "search":
                    run_tool("search_products", {"query": cmd["query"]})
                    reply = "%s: %s علبة." % (prod["name"], prod["qty"])
                else:
                    qty, unit = cmd["quantity"], cmd["unit"]
                    reason = clean_reason(cmd.get("reason"), message)
                    if cmd["action"] == "add" and unit == "palette":
                        out = run_tool("add_palettes", {
                            "product_id": prod["id"], "palettes": qty,
                            "reason": reason})
                    elif cmd["action"] == "remove" and unit == "palette":
                        factor = prod.get("pal")
                        if not factor:
                            return None
                        out = run_tool("remove_boxes", {
                            "product_id": prod["id"],
                            "quantity": int(factor) * qty,
                            "reason": reason or
                            "إخراج %d Palette" % qty})
                    elif cmd["action"] == "reconcile":
                        out = run_tool("reconcile_stock", {
                            "product_id": prod["id"], "quantity": qty,
                            "reason": reason})
                    else:
                        out = run_tool(
                            "add_boxes" if cmd["action"] == "add"
                            else "remove_boxes",
                            {"product_id": prod["id"], "quantity": qty,
                             "reason": reason})
                    if confirmations:
                        reply = confirmations[0]["summary"]
                    elif out.get("ok"):
                        verb = {"add": "زدت", "remove": "نقصت",
                                "reconcile": "ضبطت"}[cmd["action"]]
                        reply = "%s %d %s %s. الكمية الآن %s علبة." % (
                            verb, qty,
                            "Palette" if unit == "palette" else "علبة",
                            prod["name"], out.get("after_qty"))
                    elif out.get("needs_palette_factor"):
                        reply = ("معامل Palette لسلعة «%s» غير مسجل — "
                                 "شحال من علبة في Palette وحدة؟"
                                 % prod["name"])
                    elif out.get("permission_denied"):
                        reply = out.get("error")
                    else:
                        return None
        if reply is None:
            return None
        try:
            self.store.log_event(user["id"], "fast_path",
                                 {"kind": kind,
                                  "message": message[:200]})
        except Exception:
            pass
        return {"reply": reply, "operations": operations,
                "confirmations": confirmations}

    def _rate_ok(self, user_id):
        now = time.monotonic()
        dq = self._hits.setdefault(user_id, deque())
        while dq and now - dq[0] > self.rate_window:
            dq.popleft()
        if len(dq) >= self.rate_limit:
            return False
        dq.append(now)
        return True

    # ── مساعدات منتج ──
    def _products(self, force=False):
        ts, rows = self._catalog_cache
        if force or rows is None or time.monotonic() - ts > CATALOG_TTL:
            rows = self.store.list_products()
            self._catalog_cache = (time.monotonic(), rows)
        return rows

    def _resolve(self, args):
        pid = args.get("product_id")
        if pid:
            p = self.store.get_product(int(pid))
            if not p or p.get("archived"):
                return None, {"ok": False, "error": "المنتج غير موجود."}
            return p, None
        name = str(args.get("product_name") or "").strip()
        if not name:
            return None, {"ok": False,
                          "error": "حدد المنتج بالاسم أو المعرف."}
        res = resolve_product(name, self._products())
        if res["status"] == "ok":
            return self.store.get_product(res["product"]["id"]), None
        if res["status"] == "ambiguous":
            return None, {"ok": False, "ambiguous": True,
                          "candidates": res["candidates"],
                          "error": "الاسم غير واضح — اعرض المرشحين "
                                   "واسأل المستخدم أي منتج يقصد."}
        return None, {"ok": False, "error": "لم أجد منتجاً بهذا الاسم "
                                            "في قاعدة البيانات."}

    @staticmethod
    def _pub(p):
        if not p:
            return None
        return {"id": p.get("id"), "name": p.get("name"),
                "qty": p.get("quantity"), "min": p.get("minimum_stock"),
                "pal": p.get("palette_boxes"),
                "location": p.get("location"),
                "price": p.get("selling_price")}

    def _audit(self, action, user, details, ip=""):
        try:
            self.host["audit_log"](action, user, details=details, ip=ip)
        except Exception:
            pass

    # ── تنفيذ أداة واحدة (متزامن؛ يُستدعى في خيط) ──
    def execute_tool(self, user, name, args, op_key, ip=""):
        args = dict(args or {})
        if name not in TOOL_DEFS:
            return {"ok": False, "error": "أداة غير معروفة: " + str(name)}
        _desc, perm, kind, _s = TOOL_DEFS[name]
        if perm is not None and not self.perms(user).get(perm):
            return {"ok": False, "permission_denied": True,
                    "error": "ليست لديك صلاحية تنفيذ هذه العملية."}
        if kind == "client":
            return {"ok": True, "client_action": {"type": name, **args}}
        # منع التكرار: نفس المفتاح لا ينفذ مرتين
        existing = self.store.operation_get(op_key)
        if existing and existing.get("status") in ("done", "failed"):
            result = existing.get("result") or {}
            return {**result, "duplicate": True,
                    "note": "هذه العملية منفذة سابقاً بنفس المفتاح — "
                            "لم تتكرر."}
        if existing is None:
            self.store.operation_create(op_key, user["id"], name, args)
        try:
            result, before, after, verified = self._dispatch(
                user, name, args, op_key, ip)
        except Exception as e:
            log.exception("ai tool %s failed", name)
            result = {"ok": False,
                      "error": "فشلت العملية: " + type(e).__name__}
            before = after = None
            verified = False
        if not result.get("ok"):
            try:
                self.store.log_event(user["id"], "tool_error",
                                     {"tool": name, "args": _jsonable(args),
                                      "error": str(result.get("error"))[:300]})
            except Exception:
                pass
        status = "done" if result.get("ok") else "failed"
        self.store.operation_finish(op_key, before, after, result,
                                    verified, status)
        if result.get("ok") and kind in ("server", "confirmation"):
            self._audit("ai_" + name, user,
                        json.dumps(_jsonable(args), ensure_ascii=False)[:400],
                        ip)
        return result

    def _dispatch(self, user, name, args, op_key, ip):
        h = self.host
        # قراءة
        if name == "search_products":
            query = str(args.get("query") or "")
            products = self._products()  # كل الفئات، كاش قصير لحماية الحصة
            ranked = rank_products(query, products)
            matched = query
            # ختم 151: لا «لا توجد» قبل تجربة بقية عبارات الجملة —
            # اسم السلعة قد يكون أخيراً بعد السبب/العميل/الكمية.
            if not ranked or ranked[0]["score"] < 85:
                exact, cand = _fallback_exact(query, products)
                if exact:
                    ranked, matched = exact, cand
                elif not ranked:
                    for cand in _fallback_queries(query):
                        ranked = rank_products(cand, products)
                        if ranked:
                            matched = cand
                            break
            if not ranked:
                try:
                    self.store.log_event(user["id"], "search_not_found",
                                         {"query": query[:300]})
                except Exception:
                    pass
            exact = bool(ranked and ranked[0].get("exact"))
            return ({"ok": True, "products": ranked,
                     "scope": "all_categories",
                     "matched_query": matched, "exact_match": exact,
                     "note": ("مطابقة دقيقة: اعرض هذه النتائج وحدها "
                              "بصيغة «الاسم: الكمية»، ولا تضف "
                              "اقتراحات من ماركات أخرى."
                              if exact else
                              "لا مطابقة دقيقة: هذه أقرب النتائج "
                              "(5 كحد أقصى)، اعرضها بعنوان "
                              "«أقرب النتائج».")},
                    None, None, True)
        if name == "get_stock":
            p, err = self._resolve(args)
            if err:
                return err, None, None, False
            out = self._pub(p)
            out["unit"] = h["unit_ar"](p["name"]) if h.get("unit_ar") else None
            out["palette_excluded"] = bool(
                h.get("is_pal_excluded") and h["is_pal_excluded"](p["name"]))
            return {"ok": True, "product": out}, None, out, True
        if name == "low_stock":
            limit = max(1, min(int(args.get("limit") or 50), 200))
            rows = [self._pub(p) for p in self.store.list_products()
                    if (p.get("quantity") or 0)
                    <= (p.get("minimum_stock") or 0)]
            rows.sort(key=lambda r: (r["qty"] or 0))
            return ({"ok": True, "products": rows[:limit],
                     "total": len(rows)}, None, None, True)
        if name == "list_movements":
            pid = args.get("product_id")
            if not pid and args.get("product_name"):
                p, err = self._resolve(args)
                if err:
                    return err, None, None, False
                pid = p["id"]
            res = h["movements"](user, int(args.get("limit") or 30),
                                 product_id=pid,
                                 mov_type=args.get("mov_type"))
            if res is None:
                return ({"ok": False, "permission_denied": True,
                         "error": "ليست لديك صلاحية سجل الحركة."},
                        None, None, False)
            movs = [{k: _jsonable(v) for k, v in m.items()
                     if k in ("id", "type", "quantity", "date", "reason",
                              "product_name", "user_name")}
                    for m in (res.get("movements") or [])]
            return ({"ok": True, "movements": movs,
                     "summary": _jsonable(res.get("summary"))},
                    None, None, True)
        if name == "pending_orders":
            res = h["pending"](user)
            rows = [{k: _jsonable(v) for k, v in r.items()
                     if k in ("id", "pending_qty", "product_name",
                              "product_qty", "user_name", "created_at")}
                    for r in (res.get("pending") or [])]
            return {"ok": True, "pending": rows}, None, None, True
        if name == "list_invoices":
            res = h["invoice_list"](user, q=str(args.get("query") or ""),
                                    limit=int(args.get("limit") or 15))
            if res is None:
                return ({"ok": False, "permission_denied": True,
                         "error": "ليست لديك صلاحية رؤية الفواتير."},
                        None, None, False)
            return ({"ok": True, "invoices": _jsonable(
                res.get("invoices") or [])}, None, None, True)
        if name == "list_users":
            res = h["users"](user)
            if res is None:
                return ({"ok": False, "permission_denied": True,
                         "error": "ليست لديك صلاحية إدارة المستخدمين."},
                        None, None, False)
            users = [{"id": u.get("id"), "name": u.get("name"),
                      "role": u.get("role"), "active": u.get("active")}
                     for u in (res.get("users") or [])]
            return {"ok": True, "users": users}, None, None, True
        if name == "audit_recent":
            rows = h["audit_recent"](int(args.get("limit") or 15))
            return ({"ok": True, "events": _jsonable(rows)},
                    None, None, True)
        if name in ("analytics_report", "daily_report"):
            return self._analytics(user, name, args)
        # ذاكرة
        if name == "memory_save":
            kind = args.get("kind")
            if kind not in MEMORY_KINDS:
                return ({"ok": False, "error": "نوع ذاكرة غير صالح."},
                        None, None, False)
            content = str(args.get("content") or "").strip()
            if not content:
                return ({"ok": False, "error": "محتوى الذاكرة فارغ."},
                        None, None, False)
            mid = self.store.memory_add(
                user["id"], kind, content[:2000],
                source=str(args.get("source") or "user")[:80],
                confidence=float(args.get("confidence") or 1.0),
                product_id=args.get("product_id"))
            return ({"ok": True, "memory_id": mid}, None,
                    {"memory_id": mid}, True)
        if name == "memory_list":
            return ({"ok": True, "memory": self.store.memory_list(
                user["id"], kind=args.get("kind"))}, None, None, True)
        if name == "memory_update":
            ok = self.store.memory_update(
                user["id"], int(args["memory_id"]),
                content=args.get("content"), kind=args.get("kind"))
            return ({"ok": ok,
                     "error": None if ok else "المعلومة غير موجودة."},
                    None, None, ok)
        if name == "memory_delete":
            ok = self.store.memory_delete(user["id"],
                                          int(args["memory_id"]))
            return ({"ok": ok,
                     "error": None if ok else "المعلومة غير موجودة."},
                    None, None, ok)
        # كميات
        if name in ("add_boxes", "remove_boxes", "reconcile_stock",
                    "add_palettes"):
            return self._qty(user, name, args, op_key)
        if name == "set_palette_factor":
            p, err = self._resolve(args)
            if err:
                return err, None, None, False
            if h.get("is_pal_excluded") and h["is_pal_excluded"](p["name"]):
                return ({"ok": False,
                         "error": "فئتا motif وplante خارج نظام Palette."},
                        self._pub(p), None, False)
            factor = args.get("factor")
            if not isinstance(factor, int) or factor < 1:
                return ({"ok": False,
                         "error": "المعامل عدد صحيح موجب."},
                        self._pub(p), None, False)
            before = self._pub(p)
            ok, _info, emsg = h["edit_product"](
                user, p["id"], p["name"], palette=factor)
            if not ok:
                return ({"ok": False, "error": emsg}, before, None, False)
            after_p = self.store.get_product(p["id"])
            verified = bool(after_p
                            and after_p.get("palette_boxes") == factor)
            if verified:
                self.store.memory_add(
                    user["id"], "correction",
                    "منتج «%s» (id=%s): عدد العلب في Palette = %d"
                    % (p["name"], p["id"], factor),
                    source="user_correction", confidence=1.0,
                    product_id=p["id"])
            return ({"ok": True, "product": self._pub(after_p),
                     "factor": factor, "verified": verified},
                    before, self._pub(after_p), verified)
        if name == "create_product":
            pname = str(args.get("name") or "").strip()
            ok, msg = h["add_product"](
                user, pname, int(args.get("quantity") or 0),
                int(args.get("minimum_stock") or 0),
                args.get("price") or 0, str(args.get("location") or ""),
                palette=args.get("palette_boxes"))
            if not ok:
                return {"ok": False, "error": msg}, None, None, False
            created = self.store.find_product_by_name(pname)
            return ({"ok": True, "product": self._pub(created),
                     "verified": created is not None},
                    None, self._pub(created), created is not None)
        if name == "edit_product":
            p, err = self._resolve(args)
            if err:
                return err, None, None, False
            before = self._pub(p)
            ok, _info, emsg = h["edit_product"](
                user, p["id"], str(args.get("name") or p["name"]),
                location=args.get("location"), price=args.get("price"),
                minimum_stock=args.get("minimum_stock"))
            if not ok:
                return {"ok": False, "error": emsg}, before, None, False
            after_p = self.store.get_product(p["id"])
            return ({"ok": True, "product": self._pub(after_p),
                     "verified": after_p is not None},
                    before, self._pub(after_p), after_p is not None)
        # تأكيدات خطيرة: إنشاء طلب فقط، التنفيذ عبر /api/ai/confirm
        if name in ("request_edit_movement", "request_delete_movement"):
            mid = args.get("movement_id")
            try:
                tx = self.store.get_transaction(int(mid))
            except Exception:
                tx = None
            if not tx:
                return ({"ok": False, "error": "الحركة غير موجودة — "
                         "اعرض الحركات أولاً لمعرفة رقمها."},
                        None, None, False)
            if name == "request_edit_movement":
                nq = args.get("quantity")
                if nq is not None and (not isinstance(nq, int) or nq < 1):
                    return ({"ok": False, "error": "الكمية الجديدة عدد "
                             "صحيح موجب."}, tx, None, False)
                reason = clean_reason(args.get("reason"),
                                      self._ctx.get("message", "")) \
                    if args.get("reason") is not None else None
                summary = ("تعديل حركة #%s (%s %s علبة «%s»): الكمية %s، "
                           "السبب: %s" % (
                               tx["id"], tx.get("type"),
                               tx.get("quantity"),
                               tx.get("product_name"),
                               nq if nq is not None else "كما هي",
                               reason if reason is not None
                               else (tx.get("reason") or "—")))
                cargs = {"movement_id": tx["id"], "quantity": nq,
                         "reason": reason}
            else:
                summary = ("إلغاء حركة #%s (%s %s علبة «%s») وردّ "
                           "الكمية للمخزون" % (
                               tx["id"], tx.get("type"),
                               tx.get("quantity"),
                               tx.get("product_name")))
                cargs = {"movement_id": tx["id"]}
            pid = self.store.pending_create(user["id"], name, cargs, summary)
            return ({"ok": True, "confirmation": {
                        "id": pid, "action": name, "summary": summary},
                     "note": "بانتظار تأكيد المستخدم — لم يُنفذ شيء بعد."},
                    tx, {"confirmation_id": pid}, False)
        if name in ("request_delete_pending", "request_bulk_reconcile"):
            if name == "request_delete_pending":
                ids = [int(i) for i in (args.get("pending_ids") or [])
                       if str(i).isdigit()][:50]
                if not ids:
                    return ({"ok": False, "error": "حدد معرفات الطلبيات "
                             "المعلقة من pending_orders أولاً."},
                            None, None, False)
                summary = "حذف %d طلبية معلقة نهائياً من القائمة" % len(ids)
                cargs = {"pending_ids": ids}
            else:
                ids = [int(i) for i in (args.get("product_ids") or [])
                       if str(i).isdigit()][:50]
                qty = args.get("quantity")
                if not ids or not isinstance(qty, int) or qty < 0:
                    return ({"ok": False, "error": "حدد المنتجات والكمية "
                             "الفعلية للجرد الجماعي."}, None, None, False)
                summary = ("جرد جماعي: ضبط كمية %d منتج على %d"
                           % (len(ids), qty))
                cargs = {"product_ids": ids, "quantity": qty,
                         "reason": clean_reason(
                             args.get("reason"),
                             self._ctx.get("message", ""))}
            pid = self.store.pending_create(user["id"], name, cargs, summary)
            return ({"ok": True, "confirmation": {
                        "id": pid, "action": name, "summary": summary},
                     "note": "بانتظار تأكيد واحد في الواجهة — لم يُنفذ "
                             "شيء بعد ولا تسأل تأكيداً ثانياً في المحادثة."},
                    None, {"confirmation_id": pid}, False)
        if name in ("request_delete_product", "request_purge_product",
                    "request_bulk_palette"):
            if name == "request_bulk_palette":
                summary = ("تطبيق معامل Palette=%s على %d منتج"
                           % (args.get("factor"),
                              len(args.get("product_ids") or [])))
                cargs = {"factor": args.get("factor"),
                         "product_ids": args.get("product_ids") or []}
            else:
                p, err = self._resolve(args)
                if err:
                    return err, None, None, False
                summary = ("حذف (أرشفة) منتج «%s»" % p["name"]
                           if name == "request_delete_product"
                           else "حذف نهائي لمنتج «%s» وحركاته" % p["name"])
                cargs = {"product_id": p["id"], "product_name": p["name"]}
            pid = self.store.pending_create(user["id"], name, cargs, summary)
            return ({"ok": True, "confirmation": {
                        "id": pid, "action": name, "summary": summary},
                     "note": "بانتظار تأكيد المستخدم الصريح في الواجهة — "
                             "لم يُنفذ شيء بعد."},
                    None, {"confirmation_id": pid}, False)
        return {"ok": False, "error": "أداة غير منفذة: " + name}, \
            None, None, False

    def _qty(self, user, name, args, op_key):
        h = self.host
        p, err = self._resolve(args)
        # صوت: تأكيد قبل التنفيذ يعرض الفهم (سلعة/كمية/سبب) — التفريغ
        # قد يخطئ كلمات، فلا حركة صامتة من صوت غير مؤكد.
        if not err and self._ctx.get("source") == "voice" \
                and not args.get("_confirmed"):
            qty = args.get("palettes") if name == "add_palettes" \
                else args.get("quantity")
            unit = "Palette" if name == "add_palettes" else "علبة"
            verb = {"add_boxes": "إضافة", "add_palettes": "إضافة",
                    "remove_boxes": "إخراج",
                    "reconcile_stock": "جرد/ضبط"}[name]
            reason = clean_reason(args.get("reason"),
                                  self._ctx.get("message", ""))
            summary = ("%s %s %s من «%s» — السبب: %s. هل هذا صحيح؟"
                       % (verb, qty, unit, p["name"], reason or "—"))
            cargs = {"tool": name, "args": {**args, "reason": reason,
                                            "_confirmed": True},
                     "op_key": op_key}
            pid = self.store.pending_create(
                user["id"], "request_qty_write", cargs, summary)
            return ({"ok": True, "confirmation": {
                        "id": pid, "action": "request_qty_write",
                        "summary": summary},
                     "note": "تأكيد صوتي قبل التنفيذ — لم يُنفذ شيء بعد."},
                    self._pub(p), {"confirmation_id": pid}, False)
        if err:
            return err, None, None, False
        # ختم 160: الجرد (خاصة التصفير) لا ينفذ صامتاً — تأكيد واحد.
        # الصوت مرّ بتأكيده (_confirmed) فلا تأكيد مزدوج.
        if name == "reconcile_stock" and not args.get("_confirmed"):
            reason = clean_reason(args.get("reason"),
                                  self._ctx.get("message", ""))
            summary = ("جرد «%s»: ضبط الكمية على %s — السبب: %s"
                       % (p["name"], args.get("quantity"), reason or "—"))
            cargs = {"tool": name,
                     "args": {**args, "reason": reason, "_confirmed": True},
                     "op_key": op_key}
            pid = self.store.pending_create(
                user["id"], "request_qty_write", cargs, summary)
            return ({"ok": True, "confirmation": {
                        "id": pid, "action": "request_qty_write",
                        "summary": summary},
                     "note": "بانتظار تأكيد واحد في الواجهة — لم يُنفذ "
                             "شيء بعد ولا تسأل تأكيداً ثانياً."},
                    self._pub(p), {"confirmation_id": pid}, False)
        before = self._pub(p)
        old = p.get("quantity") or 0
        extra = {}
        if name == "add_palettes":
            if h.get("is_pal_excluded") and h["is_pal_excluded"](p["name"]):
                return ({"ok": False,
                         "error": "فئتا motif وplante خارج نظام Palette "
                                  "وتُحسبان بالقطعة."}, before, None, False)
            factor = h["palette_factor"](p["id"]) \
                if h.get("palette_factor") else p.get("palette_boxes")
            boxes, emsg = palette_boxes(factor, args.get("palettes"))
            if boxes is None:
                return ({"ok": False, "needs_palette_factor": True,
                         "product": before, "error": emsg},
                        before, None, False)
            qtype, quantity = "add", boxes
            extra = {"palettes": args.get("palettes"), "factor": factor,
                     "boxes": boxes}
            reason = clean_reason(args.get("reason"),
                                  self._ctx.get("message", "")) or \
                "توريد %s Palette × %s علبة" % (
                    args.get("palettes"), factor)
        else:
            quantity = args.get("quantity")
            if not isinstance(quantity, int) or quantity < 0 or \
                    (name != "reconcile_stock" and quantity == 0):
                return ({"ok": False, "error": "كمية غير صحيحة."},
                        before, None, False)
            qtype = {"add_boxes": "add", "remove_boxes": "remove",
                     "reconcile_stock": "reconcile"}[name]
            reason = clean_reason(args.get("reason"),
                                  self._ctx.get("message", ""))
        ok, msg = h["api_qty"](user, p["id"], qtype, quantity, reason,
                               op_key=op_key[:80])
        if not ok:
            return {"ok": False, "error": msg}, before, None, False
        after_p = self.store.get_product(p["id"])
        new = (after_p or {}).get("quantity")
        expected = {"add": old + quantity, "remove": old - quantity,
                    "reconcile": quantity}[qtype]
        duplicate = "مُسجَّلة مسبقاً" in str(msg)
        verified = bool(after_p is not None
                        and (new == expected or duplicate))
        return ({"ok": True, "message": msg, "product": self._pub(after_p),
                 "before_qty": old, "after_qty": new,
                 "verified": verified, **extra},
                before, self._pub(after_p), verified)

    def _analytics(self, user, name, args):
        days = max(7, min(int(args.get("days") or 30), 180))
        rows = self.store.analytics_rows(days)
        facts, estimates = [], []
        risk, slow, missing = [], [], []
        for r in rows:
            qty = r.get("quantity") or 0
            removed = r.get("remove_qty") or 0
            if qty < 0:
                facts.append({"type": "negative_stock", "id": r["id"],
                              "name": r["name"], "qty": qty})
            if qty <= (r.get("minimum_stock") or 0):
                facts.append({"type": "at_or_below_minimum", "id": r["id"],
                              "name": r["name"], "qty": qty,
                              "min": r.get("minimum_stock")})
            gaps = []
            excluded = self.host.get("is_pal_excluded") and \
                self.host["is_pal_excluded"](r["name"])
            if not excluded and not r.get("palette_boxes"):
                gaps.append("palette_factor")
            if not r.get("location"):
                gaps.append("location")
            if not r.get("selling_price"):
                gaps.append("price")
            if gaps:
                missing.append({"id": r["id"], "name": r["name"],
                                "missing": gaps})
            if removed > 0 and qty > 0:
                per_day = removed / days
                days_left = qty / per_day if per_day else None
                if days_left is not None and days_left <= 14:
                    estimates.append({
                        "type": "stockout_risk", "id": r["id"],
                        "name": r["name"], "qty": qty,
                        "removed_in_period": removed,
                        "estimated_days_left": round(days_left, 1),
                        "basis": "سرعة الإخراج آخر %d يوم" % days})
                    risk.append(r["id"])
            elif removed == 0 and qty > 0:
                slow.append({"id": r["id"], "name": r["name"], "qty": qty,
                             "days_without_removal": days})
        # ختم 151: عدد السلع (منتجات مسجلة) منفصل صراحة عن مجموع
        # الكميات — سؤال «شحال عدد السلع» جوابه total_products.
        out = {"ok": True, "days": days,
               "total_products": len(rows),
               "total_quantity_boxes": sum(r.get("quantity") or 0
                                           for r in rows),
               "products_with_stock": sum(
                   1 for r in rows if (r.get("quantity") or 0) > 0),
               "products_out_of_stock": sum(
                   1 for r in rows if (r.get("quantity") or 0) <= 0),
               "archived_products": max(
                   0, len(self.store.list_products(
                       include_archived=True)) - len(rows)),
               "category_counts": category_counts(rows),
               "count_note": "category_counts عدد حقيقي لكل فئة "
                             "(motif/120/60/plante/parquet/pierre/other) "
                             "من القاعدة — سؤال فئة جوابه منها، لا عدّ "
                             "نتائج بحث ولا ذاكرة. total_products هو عدد السلع غير "
                             "المؤرشفة في كل الفئات — نفس تعريف "
                             "عدّاد الشاشة الرئيسية تماماً "
                             "(COUNT WHERE NOT archived)؛ "
                             "archived_products المحذوفة/المؤرشفة "
                             "وحدها؛ total_quantity_boxes مجموع "
                             "العلب — لا تخلط بينها ولا تخمّن "
                             "عدداً من القوائم المقتطعة.",
               "facts": facts[:20], "estimates": estimates[:20],
               "slow_movers": slow[:20], "missing_data": missing[:20],
               "note": "الحقائق من قاعدة البيانات؛ أيام النفاد تقدير "
                       "من سرعة الحركة وليست يقيناً."}
        if name == "daily_report":
            out["today"] = self.store.today_summary()
            try:
                pend = self.host["pending"](user)
                out["pending_count"] = len(pend.get("pending") or [])
            except Exception:
                out["pending_count"] = None
        return out, None, None, True

    # ── تأكيد عملية خطيرة ──
    def confirm(self, user, pending_id, approve, ip=""):
        pend = self.store.pending_get(int(pending_id), user["id"])
        if not pend:
            return {"ok": False, "error": "طلب التأكيد غير موجود."}
        if pend["status"] != "pending":
            return {"ok": False,
                    "error": "هذا الطلب حُسم سابقاً (%s)." % pend["status"]}
        if not pend.get("alive", True):
            self.store.pending_decide(pend["id"], user["id"], "expired")
            return {"ok": False, "error": "انتهت صلاحية طلب التأكيد."}
        if not approve:
            self.store.pending_decide(pend["id"], user["id"], "rejected")
            return {"ok": True, "rejected": True,
                    "message": "أُلغي الطلب ولم يُنفذ شيء."}
        action, cargs = pend["action"], pend.get("args") or {}
        perm = (TOOL_DEFS.get(action) or (None, None))[1]
        if perm and not self.perms(user).get(perm):
            return {"ok": False, "permission_denied": True,
                    "error": "ليست لديك صلاحية تنفيذ هذه العملية."}
        if not self.store.pending_decide(pend["id"], user["id"], "approved"):
            return {"ok": False, "error": "هذا الطلب حُسم سابقاً."}
        h = self.host
        verified = False
        if action == "request_qty_write":
            tool = cargs.get("tool")
            tperm = (TOOL_DEFS.get(tool) or (None, None))[1]
            if tperm and not self.perms(user).get(tperm):
                return {"ok": False, "permission_denied": True,
                        "error": "ليست لديك صلاحية تنفيذ هذه العملية."}
            result, _b, _a, verified = self._qty(
                user, tool, cargs.get("args") or {},
                cargs.get("op_key") or ("ai-confirm:%s" % pend["id"]))
            self._catalog_cache = (0.0, None)
            self._audit("ai_confirm_qty_write", user,
                        json.dumps(_jsonable(cargs), ensure_ascii=False)[:400],
                        ip)
            return result
        if action in ("request_edit_movement", "request_delete_movement"):
            before_tx = self.store.get_transaction(cargs["movement_id"])
            if action == "request_edit_movement":
                ok, msg = h["movement_edit"](
                    user, cargs["movement_id"],
                    quantity=cargs.get("quantity"),
                    reason=cargs.get("reason"))
            else:
                ok, msg = h["movement_delete"](user, cargs["movement_id"])
            if not ok:
                return {"ok": False, "error": msg}
            after_tx = self.store.get_transaction(cargs["movement_id"])
            if action == "request_delete_movement":
                verified = after_tx is None
            else:
                verified = bool(after_tx and (
                    cargs.get("quantity") is None
                    or after_tx.get("quantity") == cargs.get("quantity")))
            self._catalog_cache = (0.0, None)
            result = {"ok": True, "message": msg, "before": before_tx,
                      "after": after_tx, "verified": verified}
            self._audit("ai_confirm_" + action, user,
                        json.dumps(_jsonable(cargs), ensure_ascii=False)[:400],
                        ip)
            return result
        if action == "request_delete_pending":
            deleted, failed = [], []
            for pd_id in cargs.get("pending_ids") or []:
                ok, info = h["pending_delete"](user, {"id": pd_id})
                (deleted if ok else failed).append(
                    info if ok else {"id": pd_id, "error": info})
            remaining = {r.get("id") for r in
                         (h["pending"](user).get("pending") or [])}
            verified = bool(deleted) and not any(
                d.get("id") in remaining for d in deleted)
            result = {"ok": bool(deleted) and not failed,
                      "deleted": deleted, "failed": failed,
                      "verified": verified,
                      "message": "حُذفت %d طلبية معلقة وتحققت من "
                                 "اختفائها من القائمة." % len(deleted)
                      if verified else
                      "لم يتحقق الحذف كاملاً — راجع القائمة."}
            self._audit("ai_confirm_" + action, user,
                        json.dumps(_jsonable(cargs), ensure_ascii=False)[:400],
                        ip)
            return result
        if action == "request_bulk_reconcile":
            done, failed = [], []
            for prod_id in cargs.get("product_ids") or []:
                ok, msg = h["api_qty"](
                    user, prod_id, "reconcile", cargs.get("quantity"),
                    cargs.get("reason") or "جرد جماعي",
                    op_key="ai-bulk:%s:%s" % (pend["id"], prod_id))
                after = self.store.get_product(prod_id)
                if ok and after and after.get("quantity") == cargs.get("quantity"):
                    done.append(prod_id)
                else:
                    failed.append({"id": prod_id, "error": msg})
            verified = bool(done) and not failed
            self._catalog_cache = (0.0, None)
            result = {"ok": verified, "reconciled": done,
                      "failed": failed, "verified": verified}
            self._audit("ai_confirm_" + action, user,
                        json.dumps(_jsonable(cargs), ensure_ascii=False)[:400],
                        ip)
            return result
        if action == "request_delete_product":
            ok, info, emsg = h["archive_product"](
                user, cargs["product_id"], True)
            if not ok:
                return {"ok": False, "error": emsg}
            after = self.store.get_product(cargs["product_id"])
            verified = bool(after and after.get("archived"))
            result = {"ok": True, "archived": cargs.get("product_name"),
                      "verified": verified}
        elif action == "request_purge_product":
            res = h["purge_product"](user, cargs["product_id"], True)
            if res is None:
                return {"ok": False, "permission_denied": True,
                        "error": "ليست لديك صلاحية الحذف النهائي."}
            ok, info = res
            if not ok:
                return {"ok": False, "error": info}
            verified = self.store.get_product(cargs["product_id"]) is None
            result = {"ok": True, "purged": cargs.get("product_name"),
                      "verified": verified}
        elif action == "request_bulk_palette":
            ok, info, emsg = h["palette_apply"](
                user, cargs.get("factor"), cargs.get("product_ids"))
            if not ok:
                return {"ok": False, "error": emsg}
            verified = all(
                (self.store.get_product(i) or {}).get("palette_boxes")
                == cargs.get("factor")
                for i in (cargs.get("product_ids") or []))
            result = {"ok": True, "applied": (info or {}).get("applied"),
                      "verified": verified}
        else:
            return {"ok": False, "error": "إجراء تأكيد غير معروف."}
        self._audit("ai_confirm_" + action, user,
                    json.dumps(_jsonable(cargs), ensure_ascii=False)[:400],
                    ip)
        return result

    # ── التفريغ الصوتي (ختم 143) ──
    async def transcribe(self, user, audio_b64, mime):
        """صوت مسجل داخل التطبيق -> نص، بنفس مزود المحادثة.

        لا حفظ للصوت إطلاقاً. الحارس: مصادقة في bot.py، حد معدل
        هنا، سقف حجم، نوع صوت معروف فقط.
        """
        if not getattr(self.provider, "configured", False):
            return {"ok": False,
                    "error": "مفتاح الذكاء الاصطناعي غير مضبوط على "
                             "الخادم (AI_API_KEY في Render)."}
        can_tr = getattr(self.provider, "can_transcribe",
                         getattr(self.provider, "is_gemini", False))
        if not can_tr:
            return {"ok": False,
                    "error": "التفريغ الصوتي الخادمي يحتاج إعداد Gemini "
                             "في Render (AI_API_BASE على "
                             "generativelanguage.googleapis.com وAI_MODEL "
                             "موديل Gemini) أو مزوداً احتياطياً Groq "
                             "بمفتاح AI_FALLBACK_API_KEY. اكتب رسالتك "
                             "نصاً الآن."}
        norm_mime = normalize_audio_mime(mime)
        if norm_mime is None:
            return {"ok": False,
                    "error": "صيغة الصوت غير مدعومة: %s"
                             % str(mime or "")[:60]}
        try:
            audio = base64.b64decode(str(audio_b64 or ""), validate=True)
        except Exception:
            return {"ok": False, "error": "بيانات الصوت غير صالحة."}
        if not audio:
            return {"ok": False, "error": "التسجيل فارغ — أعد المحاولة."}
        if len(audio) > MAX_AUDIO_BYTES:
            return {"ok": False,
                    "error": "التسجيل طويل جداً — اختصره في أقل من "
                             "30 ثانية."}
        if not self._rate_ok(user["id"]):
            return {"ok": False,
                    "error": "طلبات كثيرة في وقت قصير — انتظر قليلاً "
                             "ثم أعد المحاولة."}
        try:
            # ختم 160: قاموس أسماء السلع للتفريغ — يسمع الاسم صح
            # من أول مرة بدل بحوث فاشلة متكررة (سجل: بيكو/إي شيرا).
            try:
                names = [str(r.get("name") or "") for r in
                         await asyncio.to_thread(self._products)]
                context = "، ".join(n for n in names if n)[:3000]
            except Exception:
                context = None
            try:
                text = await self.provider.transcribe(
                    audio, norm_mime, context)
            except TypeError:  # مزود وهمي قديم بلا context
                text = await self.provider.transcribe(audio, norm_mime)
        except ProviderError as e:
            detail = (" — " + e.detail[:160]) if e.detail else ""
            return {"ok": False,
                    "error": "تعذر تفريغ الصوت الآن (%s%s). اكتب "
                             "رسالتك نصاً." % (e, detail)}
        served = getattr(self.provider, "last_served", None) or {}
        try:
            await asyncio.to_thread(
                self.store.ensure_tables)
            await asyncio.to_thread(
                self.store.usage_add, user["id"],
                served.get("model")
                or getattr(self.provider, "model", None),
                served.get("usage") or {},
                served.get("provider"))
        except Exception:
            pass
        try:
            await asyncio.to_thread(
                self.store.log_event, user["id"], "transcription",
                {"transcript": text[:1000],
                 "provider": served.get("provider"),
                 "model": served.get("model")})
        except Exception:
            pass
        return {"ok": True, "transcript": text}

    # ── المحادثة ──
    async def chat(self, user, message, conversation_id=None, ip="",
                   source="text"):
        message = str(message or "").strip()
        self._ctx = {"source": source if source in ("voice", "text")
                     else "text", "message": message}
        if not message:
            return {"ok": False, "error": "الرسالة فارغة."}
        if len(message) > 8000:
            return {"ok": False, "error": "الرسالة طويلة جداً."}
        await asyncio.to_thread(self.store.ensure_tables)
        conv = None
        if conversation_id:
            conv = await asyncio.to_thread(
                self.store.get_conversation, int(conversation_id), user["id"])
        if conv is None:
            conv = await asyncio.to_thread(
                self.store.latest_conversation, user["id"])
        if conv is None:
            cid = await asyncio.to_thread(
                self.store.create_conversation, user["id"], message[:80])
            conv = {"id": cid}
        cid = conv["id"]
        await asyncio.to_thread(self.store.add_message, cid, user["id"],
                                "user", message)
        # ختم 161: أمر بسيط واضح = تنفيذ محلي بصفر حصة، حتى بلا مفتاح
        fast = None
        try:
            fast = await asyncio.to_thread(
                self._fast_path, user, message, cid, ip)
        except Exception:
            log.exception("fast path failed; falling through to LLM")
            fast = None
        if fast is not None:
            reply = self._maybe_quota_warning(user, fast["reply"])
            await asyncio.to_thread(self.store.add_message, cid,
                                    user["id"], "assistant", reply)
            return {"ok": True, "conversation_id": cid, "reply": reply,
                    "actions": [], "operations": fast["operations"],
                    "confirmations": fast["confirmations"],
                    "provider_configured": bool(getattr(
                        self.provider, "configured", False)),
                    "fast_path": True}
        if not getattr(self.provider, "configured", False):
            reply = ("العقل يحتاج مفتاح الذكاء الاصطناعي على الخادم "
                     "(AI_API_KEY في متغيرات Render) وهو غير مضبوط حالياً، "
                     "لذلك لا أستطيع المحادثة أو تنفيذ العمليات بالذكاء "
                     "الاصطناعي. رسالتك محفوظة في السجل، وأدوات القراءة "
                     "(السجل والذاكرة وفهرس الأدوات) تعمل، وكل وظائف "
                     "التطبيق اليدوية كما هي.")
            await asyncio.to_thread(self.store.add_message, cid, user["id"],
                                    "assistant", reply)
            return {"ok": True, "conversation_id": cid, "reply": reply,
                    "actions": [], "operations": [], "confirmations": [],
                    "provider_configured": False}
        if not self._rate_ok(user["id"]):
            return {"ok": False, "conversation_id": cid,
                    "error": "طلبات كثيرة في وقت قصير — انتظر قليلاً "
                             "ثم أعد المحاولة."}
        history = await asyncio.to_thread(self.store.list_messages, cid)
        memory = await asyncio.to_thread(
            self.store.memory_list, user["id"], None, 8)
        system = SYSTEM_PROMPT
        if memory:
            system += "\n\nذاكرة مؤكدة محفوظة (مصدرها بين قوسين):\n" + \
                "\n".join("- [%s/%s] %s" % (m["kind"], m.get("source"),
                                            m["content"])
                          for m in memory)
        messages = [{"role": "system", "content": system}]
        for m in history:
            if m["role"] in ("user", "assistant") and m.get("content"):
                messages.append({"role": m["role"],
                                 "content": m["content"]})
        tools = self._provider_tools(user)
        actions, operations, confirmations = [], [], []
        _seen_calls = {}
        _search_calls = 0
        _memory_saved = False
        tool_results = []
        reply = ""
        for _step in range(MAX_TOOL_STEPS):
            try:
                resp = await self.provider.chat(messages, tools)
            except ProviderError as e:
                # ختم 143: إن رفض المزود (400) رسالة متابعة الأدوات
                # بعد تنفيذ فعلي، نطلب جواباً نصياً واحداً بلا أدوات
                # من النتائج الموجودة أصلاً — بلا إعادة تنفيذ أي أداة
                # — حتى يصل المستخدم جوابه بدل رسالة خطأ.
                if e.status == 400 and tool_results:
                    plain = [
                        {"role": "system", "content": system},
                        {"role": "user", "content": message},
                        {"role": "user", "content":
                         "نتائج أدوات التطبيق المنفذة فعلاً:\n"
                         + "\n".join(tool_results)
                         + "\nأجب المستخدم الآن من هذه النتائج فقط، "
                           "باختصار وبنفس لغته، دون طلب أدوات جديدة."}]
                    try:
                        resp2 = await self.provider.chat(plain, [])
                        try:
                            await asyncio.to_thread(
                                self.store.usage_add, user["id"],
                                resp2.get("model"),
                                resp2.get("usage") or {},
                                resp2.get("provider"))
                        except Exception:
                            pass
                        if (resp2.get("content") or "").strip():
                            reply = resp2["content"]
                            break
                    except ProviderError:
                        pass
                detail = (" — " + e.detail[:160]) if e.detail else ""
                reply = ("تعذر الاتصال بمزود الذكاء الاصطناعي الآن "
                         "(%s%s). لم يُنفذ شيء جديد؛ حاول بعد قليل أو "
                         "استعمل وظائف التطبيق اليدوية." % (e, detail))
                break
            # ختم 146: صف استهلاك لكل نداء مزود ناجح حتى بلا توكنات
            # معادة — عدّ طلبات اليوم لكل مزود/موديل لمتابعة الحصة،
            # والموديل المسجل هو من خدم فعلاً (أساسي أو احتياطي)
            usage = resp.get("usage") or {}
            try:
                await asyncio.to_thread(
                    self.store.usage_add, user["id"],
                    resp.get("model"), usage, resp.get("provider"))
            except Exception:
                pass
            calls = resp.get("tool_calls") or []
            if not calls:
                reply = resp.get("content") or ""
                break
            # ختم 143: إعادة كائن tool_call الخام حرفياً (يحمل
            # thought_signature عند Gemini)؛ البناء اليدوي احتياط فقط
            # لمزودات وهمية/قديمة لا تعطي raw.
            messages.append({
                "role": "assistant", "content": resp.get("content") or "",
                "tool_calls": [
                    c["raw"] if isinstance(c.get("raw"), dict) else
                    {"id": c["id"], "type": "function",
                     "function": {"name": c["name"],
                                  "arguments": json.dumps(
                                      c["arguments"], ensure_ascii=False)}}
                    for c in calls]})
            for c in calls:
                op_key = "ai:%s:%s" % (cid, c["id"])
                _ck = c["name"] + json.dumps(
                    _jsonable(c["arguments"]), ensure_ascii=False,
                    sort_keys=True)
                if c["name"] == "search_products":
                    _search_calls += 1
                if c["name"] == "search_products" and _search_calls > 2:
                    # ختم 160: لا بحوث فاشلة متكررة تحرق الحصة
                    result = {"ok": True, "products": [],
                              "note": "توقف البحث بعد محاولتين — اعرض "
                                      "المرشحين السابقين واسأل المستخدم "
                                      "عن الاسم الدقيق، لا تبحث مجدداً."}
                elif _ck in _seen_calls:
                    result = {**_seen_calls[_ck], "duplicate_call": True,
                              "note": "نفس النداء تكرر — أعيدت النتيجة "
                                      "دون تنفيذ/استهلاك جديد."}
                else:
                    result = await asyncio.to_thread(
                        self.execute_tool, user, c["name"], c["arguments"],
                        op_key, ip)
                    _seen_calls[_ck] = result
                if c["name"] in ("memory_save", "set_palette_factor") \
                        and result.get("ok"):
                    _memory_saved = True
                if result.get("client_action"):
                    actions.append(result["client_action"])
                if result.get("confirmation"):
                    confirmations.append(result["confirmation"])
                operations.append({"tool": c["name"],
                                   "ok": bool(result.get("ok")),
                                   "verified": result.get("verified"),
                                   "result": _jsonable(result)})
                result_json = json.dumps(_jsonable(result),
                                         ensure_ascii=False)[:1800]
                tool_results.append("%s: %s" % (c["name"], result_json))
                messages.append({
                    "role": "tool", "tool_call_id": c["id"],
                    "content": result_json})
        else:
            reply = ("نفذت عدة خطوات ولم أكمل كل شيء — راجع نتائج "
                     "العمليات المعروضة واطلب الباقي من جديد.")
        if not reply:
            reply = "تم."
        # ختم 160: لا ادعاء حفظ ذاكرة دون حفظ فعلي في هذا الدور
        if not _memory_saved and any(
                w in reply for w in ("سجلتها في الذاكرة", "حفظتها في الذاكرة",
                                     "تم حفظها في الذاكرة",
                                     "سجلت هذه المعلومة في الذاكرة",
                                     "تم تسجيلها في الذاكرة")):
            for w in ("سجلتها في الذاكرة", "حفظتها في الذاكرة",
                      "تم حفظها في الذاكرة",
                      "سجلت هذه المعلومة في الذاكرة",
                      "تم تسجيلها في الذاكرة"):
                reply = reply.replace(w, "لم أحفظها في الذاكرة بعد")
        reply = self._maybe_quota_warning(user, reply)
        await asyncio.to_thread(self.store.add_message, cid, user["id"],
                                "assistant", reply)
        return {"ok": True, "conversation_id": cid, "reply": reply,
                "actions": actions, "operations": operations,
                "confirmations": confirmations,
                "provider_configured": True}

    def export_log(self, user, days=7, fmt="csv"):
        """سجل قابل للتنزيل للإدارة: رسائل/أدوات/أخطاء/تفريغ/استهلاك.
        بلا أي سر — المفاتيح لا تُخزن أصلاً في هذه الجداول."""
        if not self.perms(user).get("admin"):
            return None
        self.store.ensure_tables()
        data = self.store.export_rows(days)
        if fmt == "json":
            return (json.dumps({"days": days, **_jsonable(data)},
                               ensure_ascii=False, indent=1),
                    "application/json", "le-roi-ai-log.json")
        buf = io.StringIO()
        buf.write("\ufeff")  # Excel يقرأ العربية صح
        w = csv.writer(buf)
        w.writerow(["time", "type", "user_id", "user", "detail"])
        for m in data.get("messages") or []:
            w.writerow([m.get("created_at"), "message:" + str(m.get("role")),
                        m.get("user_id"), m.get("user_name"),
                        m.get("content")])
        for o in data.get("operations") or []:
            w.writerow([o.get("created_at"), "tool:" + str(o.get("tool")),
                        o.get("user_id"), o.get("user_name"),
                        json.dumps({"args": o.get("args"),
                                    "result": o.get("result"),
                                    "verified": o.get("verified"),
                                    "status": o.get("status")},
                                   ensure_ascii=False)])
        for e in data.get("events") or []:
            w.writerow([e.get("created_at"), "event:" + str(e.get("kind")),
                        e.get("user_id"), e.get("user_name"),
                        json.dumps(_jsonable(e.get("detail")),
                                   ensure_ascii=False)])
        for u in data.get("usage") or []:
            w.writerow([u.get("created_at"), "usage", u.get("user_id"), "",
                        json.dumps(_jsonable(u), ensure_ascii=False)])
        return (buf.getvalue(), "text/csv; charset=utf-8",
                "le-roi-ai-log.csv")

    def history(self, user, conversation_id=None):
        self.store.ensure_tables()
        conv = None
        if conversation_id:
            conv = self.store.get_conversation(int(conversation_id),
                                               user["id"])
        if conv is None:
            conv = self.store.latest_conversation(user["id"])
        if conv is None:
            return {"ok": True, "conversation_id": None, "messages": []}
        msgs = [{"role": m["role"], "content": m.get("content") or "",
                 "created_at": m.get("created_at")}
                for m in self.store.list_messages(conv["id"], 100)
                if m["role"] in ("user", "assistant")]
        return {"ok": True, "conversation_id": conv["id"],
                "messages": msgs}
