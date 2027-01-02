#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""اختبارات Le Roi AI (ختم 142) — مزود وهمي مبرمج + host وهمي
ببيانات معزولة. لا قاعدة إنتاج ولا شبكة ولا مفاتيح."""
import asyncio
import copy

import pytest

import le_roi_ai as ai


def make_products():
    rows = [
        (1, "Chanel beige", 100, 10, 12),
        (2, "Chanel beige relief", 50, 10, 12),
        (3, "Chanel beige decor", 30, 5, 10),
        (4, "Marbre blanc 60/120", 20, 5, None),
        (5, "Motif floral", 40, 5, None),
        (6, "Plante verte", 15, 5, None),
        (7, "Parquet chene", 8, 20, 8),
    ]
    return {i: {"id": i, "name": n, "quantity": q, "minimum_stock": m,
                "location": "A1", "selling_price": 1000,
                "palette_boxes": pal, "archived": False}
            for i, n, q, m, pal in rows}


class FakeHost:
    """يحاكي دوال التطبيق الحقيقية بنفس التواقيع والدلالات المهمة:
    صلاحيات، op_key يمنع التكرار، Palette للإضافة فقط بمعامل القاعدة."""

    def __init__(self, products, transactions, perms=None):
        self.products = products
        self.transactions = transactions
        self.perms = perms or {
            "admin": True, "search": True, "add_qty": True,
            "remove": True, "add_product": True, "edit_product": True,
            "movements": True, "low_stock": True, "users": True,
            "invoice_view": True, "pending": True, "stocktake": True}
        self.audit = []
        self.pending_rows = [
            {"id": 11, "pending_qty": 22, "product_name": "Plante verte",
             "product_qty": 0, "user_name": "Hamid",
             "created_at": "2026-08-30"},
            {"id": 12, "pending_qty": 6, "product_name": "Parquet chene",
             "product_qty": 0, "user_name": "Youssef",
             "created_at": "2026-10-22"}]
        self._op_keys = set()

    def host(self):
        return {
            "perm_map": lambda user: dict(self.perms),
            "api_qty": self.api_qty,
            "api_products": lambda user, q, archived=False, low=False,
            sort=None: {"ok": True, "products": []},
            "palette_factor": lambda pid: (self.products.get(pid) or {})
            .get("palette_boxes"),
            "palette_calc": ai.palette_boxes,
            "palette_apply": self.palette_apply,
            "add_product": self.add_product,
            "edit_product": self.edit_product,
            "archive_product": self.archive_product,
            "purge_product": self.purge_product,
            "movements": self.movements,
            "pending": lambda user: {"ok": True, "pending": [
                dict(r) for r in self.pending_rows]},
            "pending_delete": self.pending_delete,
            "invoice_list": lambda user, q="", limit=15:
                {"ok": True, "invoices": []},
            "users": lambda user: {"ok": True, "users": [
                {"id": 1, "name": "Youssef", "role": "admin",
                 "active": True}]},
            "audit_log": lambda action, user=None, details="", ip="":
                self.audit.append((action, details)),
            "audit_recent": lambda limit=15: [],
            "is_pal_excluded": lambda n: str(n or "").lower()
                .startswith(("motif", "plante")),
            "unit_ar": lambda n: "كرتون",
        }

    def pending_delete(self, user, body):
        row = next((r for r in self.pending_rows
                    if r["id"] == body.get("id")), None)
        if not row:
            return False, "الطلب المعلق غير موجود."
        self.pending_rows.remove(row)
        return True, {"id": row["id"],
                      "product_name": row["product_name"],
                      "pending_qty": row["pending_qty"]}

    def api_qty(self, user, pid, qtype, quantity, reason, op_key=None):
        if op_key and op_key in self._op_keys:
            return True, ai.__dict__.get("_QTY_DUP_MSG",
                                         "⏱️ هذه العملية مُسجَّلة مسبقاً "
                                         "بنفس المفتاح — لم تتكرر الكمية.")
        p = self.products.get(pid)
        if not p or p["archived"]:
            return False, "السلعة غير موجودة."
        if op_key:
            self._op_keys.add(op_key)
        old = p["quantity"]
        p["quantity"] = {"add": old + quantity,
                         "remove": old - quantity,
                         "reconcile": quantity}[qtype]
        delta = abs(p["quantity"] - old) if qtype == "reconcile" else quantity
        if delta:
            self.transactions.append(
                {"product_id": pid, "type": qtype, "quantity": delta,
                 "user_id": user["id"], "reason": reason})
        return True, "تمت العملية بنجاح."

    def add_product(self, user, name, qty, min_stock, price, location,
                    palette=None):
        if any(p["name"].lower() == name.lower()
               for p in self.products.values()):
            return False, "توجد سلعة بنفس الاسم بالفعل."
        pid = max(self.products, default=0) + 1
        self.products[pid] = {
            "id": pid, "name": name, "quantity": qty,
            "minimum_stock": min_stock, "location": location,
            "selling_price": price, "palette_boxes": palette,
            "archived": False}
        return True, "تمت إضافة السلعة ✅"

    def edit_product(self, user, pid, name, location=None, price=None,
                     minimum_stock=None, palette=None):
        p = self.products.get(pid)
        if not p:
            return False, None, "السلعة غير موجودة."
        old = p["name"]
        p["name"] = name
        if location is not None:
            p["location"] = location
        if price is not None:
            p["selling_price"] = price
        if minimum_stock is not None:
            p["minimum_stock"] = minimum_stock
        if palette is not None:
            p["palette_boxes"] = int(palette)
        return True, {"old_name": old, "new_name": name}, None

    def archive_product(self, user, pid, archived=True):
        p = self.products.get(pid)
        if not p:
            return False, None, "السلعة غير موجودة."
        p["archived"] = bool(archived)
        return True, {"name": p["name"], "quantity": p["quantity"]}, None

    def purge_product(self, user, pid, confirm):
        p = self.products.get(pid)
        if not p or not p["archived"]:
            return False, "السلعة غير موجودة أو ليست في قائمة المحذوفة."
        del self.products[pid]
        return True, {"probe": False, "id": pid}

    def palette_apply(self, user, factor, ids):
        for i in ids:
            if i not in self.products:
                return False, None, "منتج غير موجود."
            self.products[i]["palette_boxes"] = int(factor)
        return True, {"applied": len(ids), "factor": int(factor)}, None

    def movements(self, user, limit, product_id=None, mov_type=None):
        rows = [t for t in self.transactions
                if (product_id is None or t["product_id"] == product_id)
                and (mov_type is None or t["type"] == mov_type)]
        return {"ok": True, "movements": [
            {"id": i + 1, "type": t["type"], "quantity": t["quantity"],
             "date": "2027-01-01", "reason": t.get("reason"),
             "product_name": self.products.get(
                 t["product_id"], {}).get("name", "?"),
             "user_name": "Youssef"} for i, t in enumerate(rows)],
            "summary": {"count": len(rows)}}


class FakeProvider:
    configured = True
    model = "fake-glm"

    def __init__(self, script):
        self.script = list(script)
        self.seen = []

    async def chat(self, messages, tools):
        self.seen.append(copy.deepcopy(messages))
        if not self.script:
            return {"content": "تم.", "tool_calls": [], "usage": {},
                    "model": self.model}
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def calls(*specs):
    return {"content": "", "usage": {"prompt_tokens": 10,
                                     "completion_tokens": 5,
                                     "total_tokens": 15},
            "model": "fake-glm",
            "tool_calls": [{"id": "c%d" % i, "name": n, "arguments": a}
                           for i, (n, a) in enumerate(specs)]}


def text(s):
    return {"content": s, "tool_calls": [], "usage": {},
            "model": "fake-glm"}


USER = {"id": 1, "name": "Youssef", "role": "admin", "active": True}


def make_brain(script, perms=None, provider=None):
    products, tx = make_products(), []
    fake = FakeHost(products, tx, perms=perms)
    store = ai.MemoryStore(products, tx)
    brain = ai.LeRoiBrain(fake.host(), store,
                          provider or FakeProvider(script))
    return brain, fake, store, products, tx


def run(coro):
    return asyncio.run(coro)


# ── وحدات: تطبيع/تسجيل/Palette ──

def test_normalize_sizes_and_accents():
    assert ai.normalize_name("Marbre 120/60") == \
        ai.normalize_name("marbre 60x120")
    assert ai.normalize_name("Céramique Béige") == "ceramique beige"
    assert ai.normalize_name("البيج") == ai.normalize_name("البيج")


def test_resolve_exact_variant_wins():
    products = list(make_products().values())
    res = ai.resolve_product("Chanel beige relief", products)
    assert res["status"] == "ok" and res["product"]["id"] == 2
    res = ai.resolve_product("chanel beige", products)
    assert res["status"] == "ok" and res["product"]["id"] == 1


def test_resolve_ambiguous_asks():
    res = ai.resolve_product("chanel", list(make_products().values()))
    assert res["status"] == "ambiguous"
    assert {c["id"] for c in res["candidates"]} >= {1, 2, 3}


def test_resolve_product_name_last_after_reason_customer():
    # ختم 151: السبب/العميل أولاً واسم السلعة أخيراً — لا «لا توجد»
    products = list(make_products().values())
    res = ai.resolve_product("بيع لحسان 10 علب Chanel beige relief",
                             products)
    assert res["status"] == "ok" and res["product"]["id"] == 2
    # المتغير الأطول يفوز: relief لا تُبتلع في beige
    res = ai.resolve_product("سبب البيع للعميل حسان Chanel beige",
                             products)
    assert res["status"] == "ok" and res["product"]["id"] == 1
    res = ai.resolve_product("خرج 5 علب لزبون Chanel beige decor",
                             products)
    assert res["status"] == "ok" and res["product"]["id"] == 3


def test_search_tool_product_last_all_categories():
    brain, *_ = make_brain([])
    res = brain.execute_tool(
        USER, "search_products",
        {"query": "بيع لحسان شحال عندي Chanel beige relief"}, "ai:s:1")
    assert res["ok"] and res["scope"] == "all_categories"
    assert res["products"] and res["products"][0]["id"] == 2


def test_product_count_distinct_from_quantity_sum():
    brain, _f, _s, products, _tx = make_brain([])
    res = brain.execute_tool(USER, "analytics_report", {"days": 30},
                             "ai:c:1")
    assert res["total_products"] == len(products) == 7
    assert res["total_quantity_boxes"] == \
        sum(p["quantity"] for p in products.values())
    assert res["total_products"] != res["total_quantity_boxes"]
    # نفس تعريف عدّاد الرئيسية: غير المؤرشفة فقط
    products[99] = {"id": 99, "name": "Archived old", "quantity": 500,
                    "minimum_stock": 0, "location": "", "selling_price": 0,
                    "palette_boxes": None, "archived": True}
    res = brain.execute_tool(USER, "daily_report", {}, "ai:c:2")
    assert res["total_products"] == 7
    assert res["archived_products"] == 1


def test_system_prompt_golden_rule():
    assert "القاعدة الذهبية لاسم السلعة" in ai.SYSTEM_PROMPT
    assert "لا تقل «لا توجد» أبداً" in ai.SYSTEM_PROMPT
    assert "total_products" in ai.SYSTEM_PROMPT


def test_palette_math_never_guesses():
    assert ai.palette_boxes(12, 3) == (36, None)
    boxes, err = ai.palette_boxes(None, 3)
    assert boxes is None and err
    assert ai.palette_boxes(12, 0)[0] is None
    assert ai.palette_boxes(12, 1.5)[0] is None


# ── سيناريوهات يوسف الـ15 ──

def test_01_beige_vs_relief_add_boxes():
    brain, *_rest, products, _tx = make_brain([
        calls(("add_boxes", {"product_name": "Chanel beige relief",
                             "quantity": 20})),
        text("زدت 20 علبة Chanel beige relief.")])
    out = run(brain.chat(USER, "زيد 20 علبة Chanel beige relief"))
    assert products[2]["quantity"] == 70
    assert products[1]["quantity"] == 100
    assert out["operations"][0]["verified"] is True


def test_02_add_boxes():
    brain, _f, _s, products, _tx = make_brain([
        calls(("add_boxes", {"product_name": "Chanel beige",
                             "quantity": 5})), text("تم")])
    run(brain.chat(USER, "أضف 5 علب Chanel beige"))
    assert products[1]["quantity"] == 105


def test_03_add_palettes_converts():
    brain, _f, _s, products, _tx = make_brain([
        calls(("add_palettes", {"product_name": "Chanel beige",
                                "palettes": 3})), text("تم")])
    out = run(brain.chat(USER, "زيد 3 palettes chanel beige"))
    assert products[1]["quantity"] == 100 + 36
    res = out["operations"][0]["result"]
    assert res["palettes"] == 3 and res["boxes"] == 36
    assert res["factor"] == 12 and res["verified"] is True


def test_04_missing_palette_factor_asks():
    brain, _f, _s, products, _tx = make_brain([
        calls(("add_palettes", {"product_name": "Marbre blanc 60/120",
                                "palettes": 2})),
        text("كم علبة في Palette لهذا المنتج؟")])
    out = run(brain.chat(USER, "زيد 2 palette marbre"))
    assert products[4]["quantity"] == 20
    assert out["operations"][0]["result"]["needs_palette_factor"]


def test_05_ambiguous_name_asks_with_candidates():
    brain, _f, _s, products, _tx = make_brain([
        calls(("add_boxes", {"product_name": "chanel", "quantity": 10})),
        text("أي واحد تقصد؟")])
    out = run(brain.chat(USER, "زيد 10 chanel"))
    assert products[1]["quantity"] == 100
    res = out["operations"][0]["result"]
    assert res["ambiguous"] and len(res["candidates"]) >= 3


def test_06_two_tasks_one_sentence():
    brain, _f, _s, products, _tx = make_brain([
        calls(("add_boxes", {"product_name": "Chanel beige",
                             "quantity": 10}),
              ("remove_boxes", {"product_name": "Chanel beige decor",
                                "quantity": 5})),
        text("تمت المهمتان.")])
    out = run(brain.chat(USER, "زيد 10 beige ونقص 5 decor"))
    assert products[1]["quantity"] == 110
    assert products[3]["quantity"] == 25
    assert len(out["operations"]) == 2


def test_07_followup_context_kept():
    provider = FakeProvider([
        calls(("get_stock", {"product_name": "Chanel beige relief"})),
        text("عندك 50 علبة."),
        text("نعم، relief عندها 50.")])
    brain, *_ = make_brain([], provider=provider)
    out1 = run(brain.chat(USER, "شحال عندي chanel beige relief؟"))
    run(brain.chat(USER, "واش هي نفسها اللي قلت عليها؟",
                   conversation_id=out1["conversation_id"]))
    second = provider.seen[-1]
    contents = [m["content"] for m in second if m["role"] == "user"]
    assert any("relief" in c for c in contents)
    assert len(contents) == 2


def test_08_palette_correction_saved_to_memory():
    brain, _f, store, products, _tx = make_brain([
        calls(("set_palette_factor",
               {"product_name": "Marbre blanc 60/120", "factor": 12})),
        text("حفظتها: 12 علبة في Palette.")])
    run(brain.chat(USER, "الـmarbre فيه 12 علبة في palette"))
    assert products[4]["palette_boxes"] == 12
    mem = store.memory_list(USER["id"])
    assert mem and mem[0]["kind"] == "correction"
    assert mem[0]["source"] == "user_correction"
    assert mem[0]["product_id"] == 4


def test_09_open_screen_client_action():
    brain, *_ = make_brain([
        calls(("ui_navigate", {"view": "v-mov"})), text("فتحت الحركة.")])
    out = run(brain.chat(USER, "افتح شاشة الحركة"))
    assert out["actions"] == [{"type": "ui_navigate", "view": "v-mov"}]


def test_10_filter_and_sort_client_actions():
    brain, *_ = make_brain([
        calls(("ui_filter", {"tab": "low"}),
              ("ui_sort", {"sort": "activity"})),
        text("تم.")])
    out = run(brain.chat(USER, "وريني المنخفضة مرتبة بالأكثر حركة"))
    assert {a["type"] for a in out["actions"]} == {"ui_filter", "ui_sort"}


def test_11_execute_then_verify_db():
    brain, _f, _s, products, tx = make_brain([
        calls(("remove_boxes", {"product_name": "Chanel beige decor",
                                "quantity": 30})), text("تم")])
    out = run(brain.chat(USER, "خرج 30 decor"))
    assert products[3]["quantity"] == 0
    assert tx and tx[-1]["type"] == "remove"
    assert out["operations"][0]["result"]["after_qty"] == 0
    assert out["operations"][0]["verified"] is True


def test_12_idempotent_retry_no_double():
    brain, _f, _s, products, _tx = make_brain([])
    args = {"product_name": "Chanel beige", "quantity": 10}
    r1 = brain.execute_tool(USER, "add_boxes", args, "ai:1:c0")
    r2 = brain.execute_tool(USER, "add_boxes", args, "ai:1:c0")
    assert r1["ok"] and r2.get("duplicate")
    assert products[1]["quantity"] == 110


def test_13_permission_denied():
    perms = {"admin": False, "search": True, "add_qty": False,
             "remove": False, "edit_product": False,
             "add_product": False, "movements": False,
             "low_stock": False, "users": False, "invoice_view": False,
             "pending": False, "stocktake": False}
    brain, _f, _s, products, _tx = make_brain([], perms=perms)
    res = brain.execute_tool(USER, "add_boxes",
                             {"product_name": "Chanel beige",
                              "quantity": 10}, "ai:1:x")
    assert res["permission_denied"]
    assert products[1]["quantity"] == 100
    catalog = brain.catalog(USER)
    tool = [t for t in catalog["tools"] if t["name"] == "add_boxes"][0]
    assert tool["available"] is False


def test_14_provider_outage_handled():
    provider = FakeProvider([ai.ProviderError("HTTP 503", status=503,
                                              transient=True)])
    brain, _f, _s, products, _tx = make_brain([], provider=provider)
    out = run(brain.chat(USER, "زيد 10 beige"))
    assert out["ok"] and "تعذر الاتصال" in out["reply"]
    assert products[1]["quantity"] == 100


def test_15_history_restored_after_navigation():
    brain, *_ = make_brain([text("أهلاً يوسف.")])
    out = run(brain.chat(USER, "سلام"))
    hist = brain.history(USER, out["conversation_id"])
    roles = [m["role"] for m in hist["messages"]]
    assert roles == ["user", "assistant"]
    # بلا معرف محادثة: آخر محادثة للمستخدم تُستعاد (تنقل بين الشاشات)
    assert brain.history(USER)["conversation_id"] == \
        out["conversation_id"]


# ── إضافي: تأكيدات، ذاكرة، تحليل، بلا مفتاح ──

def test_dangerous_delete_needs_confirmation():
    brain, _f, _s, products, _tx = make_brain([
        calls(("request_delete_product",
               {"product_name": "Chanel beige decor"})),
        text("أكد الحذف في الواجهة.")])
    out = run(brain.chat(USER, "احذف decor"))
    assert products[3]["archived"] is False
    conf = out["confirmations"][0]
    rejected = brain.confirm(USER, conf["id"], approve=False)
    assert rejected["rejected"] and products[3]["archived"] is False
    # طلب جديد ثم تأكيد صريح
    brain2_out = brain.execute_tool(
        USER, "request_delete_product", {"product_id": 3}, "ai:9:c1")
    cid = brain2_out["confirmation"]["id"]
    done = brain.confirm(USER, cid, approve=True)
    assert done["ok"] and done["verified"]
    assert products[3]["archived"] is True
    again = brain.confirm(USER, cid, approve=True)
    assert not again["ok"]


def test_memory_crud():
    brain, _f, store, _p, _tx = make_brain([])
    r = brain.execute_tool(USER, "memory_save",
                           {"kind": "business_rule",
                            "content": "الجمعة عطلة المحل",
                            "source": "user"}, "ai:m:1")
    mid = r["memory_id"]
    assert store.memory_list(USER["id"])[0]["content"] == \
        "الجمعة عطلة المحل"
    brain.execute_tool(USER, "memory_update",
                       {"memory_id": mid, "content": "الجمعة والسبت عطلة"},
                       "ai:m:2")
    assert "السبت" in store.memory_list(USER["id"])[0]["content"]
    brain.execute_tool(USER, "memory_delete", {"memory_id": mid}, "ai:m:3")
    assert store.memory_list(USER["id"]) == []


def test_analytics_facts_vs_estimates():
    brain, _f, _s, _p, tx = make_brain([])
    tx.append({"product_id": 7, "type": "remove", "quantity": 60,
               "user_id": 1, "reason": "بيع"})
    res = brain.execute_tool(USER, "analytics_report", {"days": 30},
                             "ai:a:1")
    assert any(f["type"] == "at_or_below_minimum" and f["id"] == 7
               for f in res["facts"])
    assert any(e["type"] == "stockout_risk" and e["id"] == 7
               for e in res["estimates"])
    assert any(m["id"] == 4 and "palette_factor" in m["missing"]
               for m in res["missing_data"])
    assert any(s["id"] == 1 for s in res["slow_movers"])


def test_no_api_key_plain_arabic_no_fake_brain():
    provider = ai.OpenAICompatibleProvider(api_key="")
    brain, _f, _s, products, _tx = make_brain([], provider=provider)
    out = run(brain.chat(USER, "زيد 10 beige"))
    assert out["provider_configured"] is False
    assert "AI_API_KEY" in out["reply"]
    assert products[1]["quantity"] == 100
    assert brain.catalog(USER)["provider_configured"] is False


def test_motif_palette_excluded():
    brain, _f, _s, products, _tx = make_brain([])
    res = brain.execute_tool(USER, "add_palettes",
                             {"product_name": "Motif floral",
                              "palettes": 2}, "ai:x:1")
    assert not res["ok"] and "motif" in res["error"]
    assert products[5]["quantity"] == 40


def test_create_and_edit_product_verified():
    brain, _f, _s, products, _tx = make_brain([])
    r = brain.execute_tool(USER, "create_product",
                           {"name": "Zellige vert", "quantity": 25,
                            "palette_boxes": 14}, "ai:p:1")
    assert r["ok"] and r["verified"] and r["product"]["pal"] == 14
    r2 = brain.execute_tool(USER, "edit_product",
                            {"product_name": "Zellige vert",
                             "location": "B3"}, "ai:p:2")
    assert r2["ok"] and r2["product"]["location"] == "B3"


def test_rate_limit():
    brain, *_ = make_brain([text("ok")] * 30)
    brain.rate_limit = 2
    run(brain.chat(USER, "سلام"))
    run(brain.chat(USER, "سلام"))
    out = run(brain.chat(USER, "سلام"))
    assert not out["ok"] and "انتظر" in out["error"]


# ── ختم 143: Gemini thought_signature + احتياط 400 + تفريغ صوتي ──

GEMINI_RAW_CALL = {
    "id": "call_1", "type": "function",
    "function": {"name": "search_products",
                 "arguments": "{\"query\": \"terracotta\"}"},
    "extra_content": {"google": {"thought_signature": "SIG-abc-123"}}}


def test_provider_preserves_raw_tool_call_and_error_detail():
    async def transport(url, headers, payload):
        return 200, {"choices": [{"message": {
            "content": "", "tool_calls": [copy.deepcopy(GEMINI_RAW_CALL)]}}],
            "usage": {}, "model": "gemini-3.5-flash-lite"}
    prov = ai.OpenAICompatibleProvider(
        api_key="test-key", base="https://generativelanguage.googleapis.com"
        "/v1beta/openai", model="gemini-3.5-flash-lite",
        transport=transport)
    out = run(prov.chat([{"role": "user", "content": "x"}], []))
    assert out["tool_calls"][0]["raw"] == GEMINI_RAW_CALL
    assert out["tool_calls"][0]["arguments"] == {"query": "terracotta"}

    async def bad(url, headers, payload):
        return 400, {"error": {"message": "thought signature missing "
                                "key=test-key " + "AIza" + "SyDUMMY123456"}}
    prov2 = ai.OpenAICompatibleProvider(
        api_key="test-key", base="https://example.invalid/v1",
        model="m", transport=bad)
    with pytest.raises(ai.ProviderError) as exc:
        run(prov2.chat([], []))
    assert exc.value.status == 400
    assert "thought signature" in exc.value.detail
    assert "test-key" not in exc.value.detail
    assert "AIza" not in exc.value.detail


def test_thought_signature_echoed_verbatim_to_provider():
    step = {"content": "", "usage": {}, "model": "gemini-3.5-flash-lite",
            "tool_calls": [{"id": "call_1", "name": "search_products",
                            "arguments": {"query": "beige"},
                            "raw": copy.deepcopy(GEMINI_RAW_CALL)}]}
    provider = FakeProvider([step, text("كاين beige.")])
    brain, *_ = make_brain([], provider=provider)
    out = run(brain.chat(USER, "شوف شحال كاين beige"))
    assert out["ok"] and "beige" in out["reply"]
    second = provider.seen[1]
    assistant = [m for m in second if m.get("role") == "assistant"
                 and m.get("tool_calls")][0]
    assert assistant["tool_calls"] == [GEMINI_RAW_CALL]


def test_400_after_tool_falls_back_without_reexecuting():
    step = calls(("add_boxes", {"product_name": "Chanel beige",
                                 "quantity": 5}))
    provider = FakeProvider([
        step,
        ai.ProviderError("HTTP 400", status=400,
                         detail="thought signature"),
        text("زدت 5 علب، الكمية الآن 105.")])
    brain, _f, _s, products, tx = make_brain([], provider=provider)
    out = run(brain.chat(USER, "نفذ العملية اللي قلت لك عليها"))
    assert out["ok"] and "105" in out["reply"]
    assert products[1]["quantity"] == 105  # نُفذت مرة واحدة فقط
    assert len(tx) == 1
    # النداء الاحتياطي بلا أدوات وبلا رسائل tool
    assert all(m.get("role") != "tool" for m in provider.seen[2])


def _gemini_provider(transport):
    return ai.OpenAICompatibleProvider(
        api_key="test-key",
        base="https://generativelanguage.googleapis.com/v1beta/openai",
        model="gemini-3.5-flash-lite", transport=transport)


def test_transcribe_gemini_native_inline_audio():
    seen = {}

    async def transport(url, headers, payload):
        seen.update(url=url, headers=headers, payload=payload)
        return 200, {"candidates": [{"content": {"parts": [
            {"text": "شوف شحال كاين terracotta"}]}}]}
    brain, *_ = make_brain([], provider=_gemini_provider(transport))
    import base64 as b64
    out = run(brain.transcribe(
        USER, b64.b64encode(b"fake-audio").decode(),
        "audio/webm;codecs=opus"))
    assert out == {"ok": True, "transcript": "شوف شحال كاين terracotta"}
    assert seen["url"].endswith(
        "/v1beta/models/gemini-3.5-flash-lite:generateContent")
    part = seen["payload"]["contents"][0]["parts"][1]["inline_data"]
    assert part["mime_type"] == "audio/webm"
    assert b64.b64decode(part["data"]) == b"fake-audio"
    assert seen["headers"]["x-goog-api-key"] == "test-key"


def test_transcribe_guards():
    import base64 as b64
    brain, *_ = make_brain([], provider=_gemini_provider(
        lambda *a: None))
    enc = lambda b: b64.b64encode(b).decode()  # noqa: E731
    assert not run(brain.transcribe(USER, "!!not-b64!!",
                                    "audio/webm"))["ok"]
    assert not run(brain.transcribe(USER, enc(b""), "audio/webm"))["ok"]
    assert not run(brain.transcribe(
        USER, enc(b"x" * (ai.MAX_AUDIO_BYTES + 1)), "audio/webm"))["ok"]
    assert not run(brain.transcribe(USER, enc(b"a"),
                                    "video/mp4"))["ok"]
    # مزود غير Gemini: رسالة عربية صريحة
    brain2, *_ = make_brain([], provider=ai.OpenAICompatibleProvider(
        api_key="k", base="https://api.z.ai/api/paas/v4",
        model="glm-4.5-flash"))
    out = run(brain2.transcribe(USER, enc(b"a"), "audio/webm"))
    assert not out["ok"] and "Gemini" in out["error"]
    # حد المعدل
    async def ok_transport(url, headers, payload):
        return 200, {"candidates": [{"content": {"parts": [
            {"text": "سلام"}]}}]}
    brain3, *_ = make_brain([], provider=_gemini_provider(ok_transport))
    brain3.rate_limit = 1
    assert run(brain3.transcribe(USER, enc(b"a"), "audio/mp4"))["ok"]
    assert not run(brain3.transcribe(USER, enc(b"a"),
                                     "audio/mp4"))["ok"]


def test_normalize_audio_mime():
    assert ai.normalize_audio_mime("audio/webm;codecs=opus") == "audio/webm"
    assert ai.normalize_audio_mime("audio/mp4") == "audio/mp4"
    assert ai.normalize_audio_mime("audio/x-m4a") == "audio/mp4"
    assert ai.normalize_audio_mime("audio/ogg;codecs=opus") == "audio/ogg"
    assert ai.normalize_audio_mime("text/plain") is None


# ── ختم 146: مزود احتياطي مجاني تلقائي (Groq) ──

def _scripted_transport(script, seen):
    """نقل وهمي: كل خطوة (status, data) أو استثناء شبكة."""
    steps = list(script)

    async def transport(url, headers, payload):
        seen.append({"url": url, "headers": headers, "payload": payload})
        step = steps.pop(0) if steps else (200, {
            "choices": [{"message": {"content": "تم.", "tool_calls": []}}],
            "usage": {}, "model": "scripted"})
        if isinstance(step, Exception):
            raise step
        return step
    return transport


def _ok_chat(model, content="جواب الاحتياطي"):
    return 200, {"choices": [{"message": {"content": content,
                                          "tool_calls": []}}],
                 "usage": {"prompt_tokens": 3, "completion_tokens": 2,
                           "total_tokens": 5},
                 "model": model}


def _chain(primary_script, fallback_script, clock=None):
    pseen, fseen = [], []
    primary = ai.OpenAICompatibleProvider(
        api_key="prim-key",
        base="https://generativelanguage.googleapis.com/v1beta/openai",
        model="gemini-3.5-flash-lite",
        transport=_scripted_transport(primary_script, pseen),
        sleep=lambda s: asyncio.sleep(0))
    fallback = ai.OpenAICompatibleProvider(
        api_key="fb-key", base="https://api.groq.com/openai/v1",
        model="openai/gpt-oss-120b",
        transport=_scripted_transport(fallback_script, fseen),
        sleep=lambda s: asyncio.sleep(0))
    chain = ai.FallbackProvider(primary, fallback, clock=clock)
    return chain, pseen, fseen


def test_fallback_serves_on_primary_429_and_cooldown_skips_primary():
    now = [1000.0]
    chain, pseen, fseen = _chain(
        [(429, {"error": "quota"})],
        [_ok_chat("openai/gpt-oss-120b"), _ok_chat("openai/gpt-oss-120b")],
        clock=lambda: now[0])
    out = run(chain.chat([{"role": "user", "content": "سلام"}], []))
    assert out["content"] == "جواب الاحتياطي"
    assert out["provider"] == "groq"
    assert out["model"] == "openai/gpt-oss-120b"
    assert len(pseen) == 1 and len(fseen) == 1
    assert chain.in_cooldown
    # النداء التالي داخل التهدئة: الاحتياطي مباشرة بلا لمس الأساسي
    out2 = run(chain.chat([{"role": "user", "content": "سلام"}], []))
    assert out2["provider"] == "groq"
    assert len(pseen) == 1 and len(fseen) == 2


def test_cooldown_expiry_probes_primary_again():
    now = [1000.0]
    chain, pseen, fseen = _chain(
        [(429, {"error": "quota"}), _ok_chat("gemini-3.5-flash-lite",
                                             "عاد الأساسي")],
        [_ok_chat("openai/gpt-oss-120b")],
        clock=lambda: now[0])
    run(chain.chat([], []))
    assert chain.in_cooldown
    now[0] += 1801  # بعد تهدئة 30 دقيقة
    out = run(chain.chat([], []))
    assert out["provider"] == "gemini" and "عاد" in out["content"]
    assert len(pseen) == 2 and len(fseen) == 1
    assert not chain.in_cooldown


def test_fallback_on_401_and_5xx_but_not_400():
    for status in (401, 403, 503):
        chain, pseen, fseen = _chain(
            [(status, {"error": "x"})], [_ok_chat("openai/gpt-oss-120b")])
        out = run(chain.chat([], []))
        assert out["provider"] == "groq", status
        assert not chain.in_cooldown  # التهدئة للـ429 فقط
    chain, pseen, fseen = _chain(
        [(400, {"error": "bad request"})],
        [_ok_chat("openai/gpt-oss-120b")])
    with pytest.raises(ai.ProviderError) as exc:
        run(chain.chat([], []))
    assert exc.value.status == 400
    assert len(fseen) == 0  # 400 لا يذهب للاحتياطي


def test_no_fallback_key_unchanged_behavior(monkeypatch):
    monkeypatch.delenv("AI_FALLBACK_API_KEY", raising=False)
    prov = ai.provider_from_env(primary_key="k",
                                primary_base="https://example.invalid/v1",
                                primary_model="m")
    assert isinstance(prov, ai.OpenAICompatibleProvider)
    assert not isinstance(prov, ai.FallbackProvider)
    # وسلسلة بلا احتياطي مضبوط تتصرف كالأساسي (429 يخرج كما هو)
    chain, pseen, _f = _chain([(429, {"error": "quota"}),
                               (429, {"error": "quota"})], [])
    chain.fallback = ai.OpenAICompatibleProvider(api_key="")
    with pytest.raises(ai.ProviderError) as exc:
        run(chain.chat([], []))
    assert exc.value.status == 429


def test_both_providers_fail_clean_arabic_error():
    chain, _p, _f = _chain([(429, {"error": "quota"})],
                           [(503, {"error": "down"})])
    with pytest.raises(ai.ProviderError) as exc:
        run(chain.chat([], []))
    assert "الأساسي والاحتياطي" in str(exc.value)
    # وعبر المحادثة كاملة: رد عربي واضح لا استثناء
    chain2, _p, _f = _chain([(500, {"error": "x"})],
                            [(500, {"error": "y"})])
    brain, *_ = make_brain([], provider=chain2)
    out = run(brain.chat(USER, "سلام"))
    assert out["ok"] and "تعذر الاتصال" in out["reply"]


def test_fallback_usage_recorded_with_fallback_model():
    chain, _p, _f = _chain([(429, {"error": "quota"})],
                           [_ok_chat("openai/gpt-oss-120b")])
    brain, _fake, store, _prods, _tx = make_brain([], provider=chain)
    out = run(brain.chat(USER, "شحال كاين beige"))
    assert out["ok"]
    assert store.usage[-1]["provider"] == "groq"
    assert store.usage[-1]["model"] == "openai/gpt-oss-120b"
    cat = brain.catalog(USER)
    assert cat["fallback_configured"] is True
    assert cat["fallback_model"] == "openai/gpt-oss-120b"
    assert cat["primary_in_cooldown"] is True
    today = {(r["provider"], r["model"]): r["requests"]
             for r in cat["usage_today"]}
    assert today[("groq", "openai/gpt-oss-120b")] == 1


def test_transcribe_falls_back_to_groq_whisper():
    import base64 as b64
    pseen, fseen = [], []
    primary = ai.OpenAICompatibleProvider(
        api_key="prim-key",
        base="https://generativelanguage.googleapis.com/v1beta/openai",
        model="gemini-3.5-flash-lite",
        transport=_scripted_transport([(429, {"error": "quota"})], pseen))
    fallback = ai.OpenAICompatibleProvider(
        api_key="fb-key", base="https://api.groq.com/openai/v1",
        model="openai/gpt-oss-120b",
        transport=_scripted_transport(
            [(200, {"text": "شوف شحال كاين terracotta"})], fseen))
    chain = ai.FallbackProvider(primary, fallback)
    brain, _fake, store, _prods, _tx = make_brain([], provider=chain)
    out = run(brain.transcribe(
        USER, b64.b64encode(b"fake-audio").decode(), "audio/webm"))
    assert out == {"ok": True, "transcript": "شوف شحال كاين terracotta"}
    assert fseen[0]["url"].endswith("/audio/transcriptions")
    form = fseen[0]["payload"]
    assert form["model"] == "whisper-large-v3-turbo"
    assert form["language"] == "ar"
    assert form["file"][0] == "audio.webm"
    assert form["file"][1] == b"fake-audio"
    assert fseen[0]["headers"]["Authorization"] == "Bearer fb-key"
    assert store.usage[-1]["provider"] == "groq"
    assert store.usage[-1]["model"] == "whisper-large-v3-turbo"
    assert chain.in_cooldown


def test_provider_from_env_builds_chain_with_groq_defaults(monkeypatch):
    monkeypatch.setenv("AI_FALLBACK_API_KEY", "fb-key")
    monkeypatch.delenv("AI_FALLBACK_API_BASE", raising=False)
    monkeypatch.delenv("AI_FALLBACK_MODEL", raising=False)
    prov = ai.provider_from_env(primary_key="k")
    assert isinstance(prov, ai.FallbackProvider)
    assert prov.fallback.base == "https://api.groq.com/openai/v1"
    assert prov.fallback.model == "openai/gpt-oss-120b"
    assert prov.fallback.label == "groq"
    assert prov.can_transcribe  # Whisper عند الاحتياطي


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))


# ── ختم 152: حركة/بحث ضبابي/سبب صوتي/سجل/حصة ──

def _host_with_movements(brain_fake):
    brain, fake, store, products, tx = brain_fake
    def movement_edit(user, mid, quantity=None, reason=None):
        t = tx[mid - 1]
        sign = 1 if t["type"] == "add" else -1
        old = t["quantity"]
        new = old if quantity is None else quantity
        products[t["product_id"]]["quantity"] += sign * (new - old)
        t["quantity"] = new
        if reason is not None:
            t["reason"] = reason
        return True, "عُدّلت الحركة ✓"
    def movement_delete(user, mid):
        t = tx.pop(mid - 1)
        sign = 1 if t["type"] == "add" else -1
        products[t["product_id"]]["quantity"] -= sign * t["quantity"]
        return True, "أُلغيت الحركة ✓"
    brain.host["movement_edit"] = movement_edit
    brain.host["movement_delete"] = movement_delete
    return brain, fake, store, products, tx


def test_movement_edit_and_delete_with_confirmation():
    brain, fake, store, products, tx = _host_with_movements(
        make_brain([]))
    tx.append({"product_id": 1, "type": "remove", "quantity": 10,
               "user_id": 1, "reason": "بيع"})
    products[1]["quantity"] = 90
    r = brain.execute_tool(USER, "request_edit_movement",
                           {"movement_id": 1, "quantity": 6,
                            "reason": "بيع"}, "op-mv1")
    assert r["ok"] and r["confirmation"]
    assert products[1]["quantity"] == 90  # لا تنفيذ قبل التأكيد
    out = brain.confirm(USER, r["confirmation"]["id"], True)
    assert out["ok"] and out["verified"]
    assert tx[0]["quantity"] == 6 and products[1]["quantity"] == 94
    r2 = brain.execute_tool(USER, "request_delete_movement",
                            {"movement_id": 1}, "op-mv2")
    out2 = brain.confirm(USER, r2["confirmation"]["id"], True)
    assert out2["ok"] and out2["verified"] and not tx
    assert products[1]["quantity"] == 100


def test_fuzzy_partial_and_synonym_search():
    products = list(make_products().values())
    assert ai.resolve_product("chanel relief", products)["status"] in (
        "ok", "ambiguous")
    r = ai.rank_products("شانيل بيج ريليف", products)
    assert r and r[0]["name"] == "Chanel beige relief"
    r2 = ai.rank_products("parquet chen", products)  # ناقص حرف
    assert r2 and r2[0]["name"] == "Parquet chene"
    r3 = ai.rank_products("رخام ابيض", products)
    assert r3 and "Marbre" in r3[0]["name"]


def test_clean_reason_drops_misheard_words():
    assert ai.clean_reason("بيع لحسان", "بيع لحسان 5 علب") == "بيع لحسان"
    assert ai.clean_reason("كلمات مخترعة غريبة",
                           "نقص 5 علب chanel") == ""
    assert ai.clean_reason("", "نقص 5") == ""


def test_voice_write_needs_confirmation_and_clean_reason():
    brain, fake, store, products, tx = make_brain([
        calls(("remove_boxes", {"product_name": "Chanel beige",
                                "quantity": 5,
                                "reason": "كلمات مسموعة خطأ"})),
        text("أكد من فضلك")])
    out = run(brain.chat(USER, "نقص 5 علب chanel beige",
                         source="voice"))
    assert out["confirmations"], out
    assert products[1]["quantity"] == 100 and not tx
    conf = out["confirmations"][0]
    assert "السبب: —" in conf["summary"]
    done = brain.confirm(USER, conf["id"], True)
    assert done["ok"] and products[1]["quantity"] == 95
    assert tx and not tx[0]["reason"]


def test_export_log_admin_only_csv_json():
    brain, fake, store, products, tx = make_brain([text("سلام")])
    run(brain.chat(USER, "سلام"))
    store.log_event(1, "search_not_found", {"query": "xyz"})
    body, ctype, fname = brain.export_log(USER, 7, "csv")
    assert "search_not_found" in body and fname.endswith(".csv")
    body_j, _, _ = brain.export_log(USER, 7, "json")
    assert "messages" in body_j
    brain2, *_ = make_brain([], perms={"search": True})
    assert brain2.export_log(USER, 7, "csv") is None


def test_quota_caps():
    assert ai.MAX_TOOL_STEPS <= 5
    assert ai.HISTORY_LIMIT <= 16


def test_log_download_one_time_link_for_android_webview():
    """ختم 158: blob: يفشل في DownloadManager — رابط https لمرة واحدة."""
    import hashlib, pathlib, re, secrets as _sec
    root = pathlib.Path(__file__).parent
    bot = (root / "bot.py").read_text(encoding="utf-8")
    # extract and exec the token helpers in isolation
    m = re.search(r"_AI_LOG_DL_TOKENS = \{\}.*?return rec\n", bot, re.S)
    assert m, "token helpers missing"
    ns = {"hashlib": hashlib, "_pwa_secrets": _sec}
    exec(m.group(0), ns)
    tok = ns["_ai_log_dl_issue"]({"id": 1, "role": "admin"}, 7, "csv")
    # ختم 159: HEAD لا يستهلك، وحتى 3 جلبات GET (WebView يكتشف المرفق
    # أولاً ثم DownloadManager يعيد الجلب — الاستعمال الواحد كان يفشل)
    for _ in range(3):
        assert ns["_ai_log_dl_consume"](tok, consume=False)
    rec = ns["_ai_log_dl_consume"](tok)
    assert rec and rec[0]["id"] == 1 and rec[2] == 7
    assert ns["_ai_log_dl_consume"](tok)  # إعادة جلب DownloadManager
    assert ns["_ai_log_dl_consume"](tok)  # ثالث جلب مسموح
    assert ns["_ai_log_dl_consume"](tok) is None  # تجاوز الحد
    assert ns["_ai_log_dl_consume"]("bogus") is None
    # ترويسات صريحة لمدير تنزيلات أندرويد
    assert "filename*=UTF-8" in bot
    assert '"Content-Length"' in bot and '"Cache-Control": "no-store"' in bot
    assert 'request.method != "HEAD"' in bot
    assert 'add_post("/api/ai/log/export-link"' in bot
    for name in ("index.html", "pwa.html"):
        html = (root / name).read_text(encoding="utf-8")
        assert "/api/ai/log/export-link" in html
        assert "__leRoiAndroid" in html.split("aiBrainDownloadLog")[1][:600]


# ── ختم 160: إصلاحات أخطاء السجل ──

def test_rank_exact_tokens_beat_fuzzy_neighbours():
    rows = [
        {"id": 1, "name": "Damas beige 45/90 Gala ceram", "quantity": 5},
        {"id": 2, "name": "Dallas beige 30x90 CERAM DECOR", "quantity": 5},
        {"id": 3, "name": "Mara marfil satine 30/90 TECHNO CERAM",
         "quantity": 5},
        {"id": 4, "name": "Rain marfil 45/90 techno ceram", "quantity": 5},
        {"id": 5, "name": "pierre Ardisia beige 30/45 ceral",
         "quantity": 5},
        {"id": 6, "name": "Mineral beige 45/45 TECHNO CERAM",
         "quantity": 5},
    ]
    assert ai.rank_products("Dallas beige", rows)[0]["id"] == 2
    assert ai.rank_products("Rain marfil", rows)[0]["id"] == 4
    assert ai.rank_products("mineral beige", rows)[0]["id"] == 6


def test_category_counts_real():
    rows = [{"name": "pierre A"}, {"name": "pierre B"},
            {"name": "parquet C"}, {"name": "motif D"},
            {"name": "120/60 E"}, {"name": "plante F"},
            {"name": "Chanel beige"},
            {"name": "pierre G", "archived": True}]
    counts = ai.category_counts(rows)
    assert counts == {"motif": 1, "120/60": 1, "plante": 1,
                      "parquet": 1, "pierre": 2, "other": 1}


def test_analytics_category_counts():
    brain, fake, store, products, tx = make_brain([])
    res = brain.execute_tool(USER, "analytics_report", {}, "op-cat")
    assert res["category_counts"]["motif"] == 1
    assert res["category_counts"]["parquet"] == 1
    assert sum(res["category_counts"].values()) == res["total_products"]


def test_delete_pending_confirmation_and_verify():
    brain, fake, store, products, tx = make_brain([])
    res = brain.execute_tool(USER, "request_delete_pending",
                             {"pending_ids": [11, 12]}, "op-pd")
    assert res["confirmation"] and len(fake.pending_rows) == 2
    out = brain.confirm(USER, res["confirmation"]["id"], True)
    assert out["ok"] and out["verified"] and fake.pending_rows == []


def test_bulk_reconcile_one_confirmation():
    brain, fake, store, products, tx = make_brain([])
    res = brain.execute_tool(USER, "request_bulk_reconcile",
                             {"product_ids": [1, 2], "quantity": 0},
                             "op-br")
    assert products[1]["quantity"] == 100  # لا تنفيذ قبل التأكيد
    out = brain.confirm(USER, res["confirmation"]["id"], True)
    assert out["ok"] and out["verified"]
    assert products[1]["quantity"] == 0 and products[2]["quantity"] == 0


def test_single_reconcile_requires_confirmation():
    brain, fake, store, products, tx = make_brain([])
    res = brain.execute_tool(USER, "reconcile_stock",
                             {"product_id": 1, "quantity": 0}, "op-rc")
    assert res["confirmation"] and products[1]["quantity"] == 100
    out = brain.confirm(USER, res["confirmation"]["id"], True)
    assert out["ok"] and products[1]["quantity"] == 0


def test_search_capped_at_two_per_message():
    script = [calls(("search_products", {"query": "إي شيرا"})),
              calls(("search_products", {"query": "Echira"})),
              calls(("search_products", {"query": "Ichira"})),
              text("ما لقيتهاش، اعطيني الاسم الدقيق.")]
    brain, fake, store, products, tx = make_brain(script)
    out = run(brain.chat(USER, "إي شيرا"))
    ops = [o for o in out["operations"]
           if o["tool"] == "search_products"]
    assert len(ops) == 3
    assert "توقف البحث" in ops[2]["result"]["note"]


def test_memory_claim_corrected_when_not_saved():
    brain, fake, store, products, tx = make_brain(
        [text("تم، سجلتها في الذاكرة.")])
    out = run(brain.chat(USER, "عدد pierre هو 48"))
    assert "سجلتها في الذاكرة" not in out["reply"]
    assert "لم أحفظها" in out["reply"]


def test_prompt_rules_160():
    for needle in ("category_counts", "request_delete_pending",
                   "request_bulk_reconcile", "باط/باليت",
                   "تأكيد واحد فقط", "بلا معرفات"):
        assert needle in ai.SYSTEM_PROMPT


# ── ختم 161: حل الحصة ──

def test_fast_path_stock_query_zero_llm():
    brain, fake, store, products, tx = make_brain([])
    products[8] = {"id": 8, "name": "Dallas beige", "quantity": 42,
                   "minimum_stock": 5, "location": "A2",
                   "selling_price": 1000, "palette_boxes": 10,
                   "archived": False}
    products[9] = {"id": 9, "name": "Damas beige", "quantity": 7,
                   "minimum_stock": 5, "location": "A2",
                   "selling_price": 1000, "palette_boxes": 10,
                   "archived": False}
    brain._catalog_cache = (0.0, None)
    out = run(brain.chat(USER, "شحال كاين Dallas beige؟"))
    assert out["fast_path"] is True
    assert "Dallas beige: 42" in out["reply"]
    assert brain.provider.seen == []  # صفر نداء LLM
    assert any(e["kind"] == "fast_path" for e in store.events)


def test_fast_path_remove_reason_first_and_last():
    brain, fake, store, products, tx = make_brain([])
    out = run(brain.chat(USER, "بيع لحسان 10 علب Chanel beige relief"))
    assert out["fast_path"] and products[2]["quantity"] == 40
    assert tx[-1]["reason"] == "بيع لحسان"
    out = run(brain.chat(
        USER, "نقص 5 علب chanel beige سبب بيع لرابح"))
    assert out["fast_path"] and products[1]["quantity"] == 95
    assert "رابح" in tx[-1]["reason"]
    out = run(brain.chat(
        USER, "سبب بيع لحسان نقص 5 علب chanel beige decor"))
    assert out["fast_path"] and products[3]["quantity"] == 25
    assert brain.provider.seen == []


def test_fast_path_counts_and_low_stock():
    brain, *_ = make_brain([])
    out = run(brain.chat(USER, "شحال عندي من سلعة"))
    assert out["fast_path"] and "7 سلعة" in out["reply"]
    out = run(brain.chat(USER, "عدد parquet"))
    assert out["fast_path"] and "parquet فيها 1" in out["reply"]
    out = run(brain.chat(USER, "السلع الناقصة"))
    assert out["fast_path"] and "Parquet chene" in out["reply"]
    assert brain.provider.seen == []


def test_fast_path_ambiguous_falls_through_to_llm():
    brain, fake, store, products, tx = make_brain([text("أي beige؟")])
    out = run(brain.chat(USER, "شوف شحال كاين beige"))
    assert not out.get("fast_path")
    assert brain.provider.seen  # الغموض للـLLM كما كان


def test_fast_path_voice_write_still_confirms():
    brain, fake, store, products, tx = make_brain([])
    out = run(brain.chat(USER, "نقص 5 علب chanel beige",
                         source="voice"))
    assert out["fast_path"] and out["confirmations"]
    assert products[1]["quantity"] == 100 and not tx
    done = brain.confirm(USER, out["confirmations"][0]["id"], True)
    assert done["ok"] and products[1]["quantity"] == 95


def test_third_provider_chain_and_no_key_unchanged(monkeypatch):
    monkeypatch.delenv("AI_FALLBACK_API_KEY", raising=False)
    monkeypatch.delenv("AI_FALLBACK2_API_KEY", raising=False)
    prov = ai.provider_from_env(primary_key="k")
    assert not isinstance(prov, ai.FallbackProvider)
    monkeypatch.setenv("AI_FALLBACK_API_KEY", "g")
    monkeypatch.setenv("AI_FALLBACK2_API_KEY", "o")
    prov = ai.provider_from_env(primary_key="k")
    assert isinstance(prov, ai.FallbackProvider)
    assert prov.fallback_configured and prov.fallback2_configured
    assert "openrouter" in prov.fallback.base
    assert prov.fallback.label == "openrouter"


def test_third_provider_serves_after_primary_and_groq_fail():
    def failing(label):
        class P:
            configured = True
            model = label + "-m"
            can_transcribe = False
            last_served = None
            async def chat(self, messages, tools, attempts=1):
                raise ai.ProviderError("HTTP 429", status=429,
                                       transient=True)
        p = P(); p.label = label
        return p
    class Third(FakeProvider):
        label = "openrouter"
        async def chat(self, messages, tools, attempts=1):
            return await super().chat(messages, tools)
    third = Third([text("من الثالث")])
    chain = ai.FallbackProvider(
        ai.FallbackProvider(failing("gemini"), failing("groq")),
        third)
    out = run(chain.chat([], []))
    assert out["content"] == "من الثالث"


def test_quota_warning_once_and_catalog_remaining(monkeypatch):
    monkeypatch.setenv("AI_DAILY_BUDGET", "10")
    brain, fake, store, products, tx = make_brain([text("سلام"),
                                                   text("سلام")])
    for _ in range(8):
        store.usage_add(1, "m", {"total_tokens": 1}, "gemini")
    cat = brain.catalog(USER)
    assert cat["quota"]["used_today"] == 8
    assert cat["quota"]["remaining"] == 2
    out1 = run(brain.chat(USER, "سلام"))
    assert "تنبيه حصة" in out1["reply"]
    out2 = run(brain.chat(USER, "سلام"))
    assert "تنبيه حصة" not in out2["reply"]  # مرة واحدة/يوم


# ── ختم 162: مطابقة دقيقة وحدها، بلا اقتراحات غير مرغوبة ──

_CHANEL_ROWS = [
    {"id": 1, "name": "Chanel beige 30/90 ceram decor", "quantity": 117},
    {"id": 2, "name": "Chanel beige relief 30/90 ceram decor",
     "quantity": 0},
    {"id": 3, "name": "motif Chanel beige 30/90 ceram decor",
     "quantity": 60},
    {"id": 4, "name": "Axel beige 30/30 bati ceram", "quantity": 196},
    {"id": 5, "name": "Carla beige 30/90 ceram decor", "quantity": 55},
    {"id": 6, "name": "Carla beige 60/60 elva ceram", "quantity": 0},
    {"id": 7, "name": "pierre Ardisia beige 30/45 ceral", "quantity": 0},
    {"id": 8, "name": "plante Sucree beige 08/45 chlef", "quantity": 0},
]


def test_rank_exact_only_no_other_brands():
    ranked = ai.rank_products("Chanel beige", _CHANEL_ROWS)
    assert [r["id"] for r in ranked] == [1, 2, 3] or \
        sorted(r["id"] for r in ranked) == [1, 2, 3]
    assert all(r["exact"] for r in ranked)
    names = " ".join(r["name"] for r in ranked)
    for unwanted in ("Axel", "Carla", "Ardisia", "Sucree"):
        assert unwanted not in names


def test_rank_fuzzy_only_when_no_exact_max5():
    rows = _CHANEL_ROWS + [
        {"id": 9 + i, "name": "Brand%d beige ceram" % i, "quantity": i}
        for i in range(6)]
    ranked = ai.rank_products("Chanel beig", rows)  # خطأ إملائي
    assert ranked and len(ranked) <= 5
    assert not any(r["exact"] for r in ranked)


def test_fast_path_chanel_beige_variants_only():
    brain, fake, store, products, tx = make_brain([])
    products.clear()
    for r in _CHANEL_ROWS:
        products[r["id"]] = {**r, "minimum_stock": 5, "location": "A1",
                             "selling_price": 1000, "palette_boxes": 10,
                             "archived": False}
    brain._catalog_cache = (0.0, None)
    out = run(brain.chat(USER, "Chanel beige"))
    assert out["fast_path"] is True and brain.provider.seen == []
    for wanted in ("Chanel beige 30/90 ceram decor: 117",
                   "Chanel beige relief", "motif Chanel beige"):
        assert wanted in out["reply"]
    for unwanted in ("Axel", "Carla", "Ardisia", "Sucree",
                     "search_products", "أقرب النتائج"):
        assert unwanted not in out["reply"]


def test_search_tool_exact_flag_and_prompt_rule():
    brain, *_ = make_brain([])
    res = brain.execute_tool(USER, "search_products",
                             {"query": "Chanel beige"}, "op-exact162")
    assert res["ok"] and res["exact_match"] is True
    assert all(p["exact"] for p in res["products"])
    assert "أقرب النتائج" in ai.SYSTEM_PROMPT
    assert "أسماء الأدوات الداخلية" in ai.SYSTEM_PROMPT


def test_frontend_ops_hide_internal_tool_names():
    from pathlib import Path
    root = Path(__file__).parent
    for name in ("index.html", "pwa.html"):
        html = (root / name).read_text(encoding="utf-8")
        seg = html.split("function aiBrainAddOps")[1][:1200]
        assert "READ_ONLY" in seg and "search_products:1" in seg
        assert 'mark + ": " + o.tool' not in seg
