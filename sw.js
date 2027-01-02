// Service Worker — نسخة GitHub Pages (leroiceramique.github.io)
// نفس منطق نسخة الخادم: الصفحات شبكة أولاً + API مرور مباشر بلا تخزين.
/* ختم 135: طبقة الشفاء الذاتي في pwa.html — أي نسخة عالقة تكتشف version.json الأحدث وتحدّث نفسها + فحص الإصدار عبر جذر API + كاش جديد يُجبر العامل القديم المعلّق على الاستبدال */
/* ختم 134: تحسين الأنماط السبعة + الهويات البصرية (نهاري/ليلي) + برغندي للشبكة — كاش جديد */
/* ختم 136: رفع إجباري لبلاغ المالك «بعض الأنماط تظهر على صفحة الويب ولا تظهر على التطبيق» — كاش جديد يجبر كل نسخة عالقة على بطاقة «العرض» الكاملة بكل الأنماط + تنبيه إلزامي لأي وكيل ذكاء اصطناعي: التطبيق أولاً ثم صفحة الويب لا العكس */
const CACHE = "ceram-pwa-gp-v160";  /* ختم 139: الرصيف البارز للزر المركزي بدل قوس الفقاعات (بلاغ المالك «بشع وغير احترافي») — تجديد الكاش إجباري لجلب النسخة الجديدة على التطبيق وصفحة الويب. */  /* ختم 132: النمط الثالث «التنقل بالسحب» في بطاقة العرض + إصلاحات الخادم الخمسة (Neon/IP/البريد/الإشعارات/Webhook) */  /* ختم 131: إزالة منطقة «الأفكار» نهائياً من بطاقة «العرض» بطلب المالك — لا آلية إضافة يدوية */  /* ختم 130: قسم «العرض» — إعادة البوابة المفقودة منذ ختم 122 + الاسم الجديد بدل «الثيمات» + منطقة أفكار قابلة للتوسعة + تبويبات الدخول/حساب جديد (يُستبدل بالإصدار وقت توليد الحزمة فيتجدد الكاش مع كل نشر Pages) */  /* ختم 128: إصلاح وسم إغلاق قسم الفاتورة المفقود في pwa.html — الملف الشخصي والتحديثات والطلبات والمستخدمون تعرض محتواها */  /* ختم 127:  /* ختم 127: الشريط البرتقالي داخل واجهة المخزون #v-inv فقط + حذف حقن البحث العلوي العالمي نهائياً + حارس v127guard الشريط في المخزون فقط + أزرار الرأس المتساوية + تبديل الحركة/الفاتورة + صانع الصور الجاهزة */  /* ختم 124: الهوية الفاتحة الباردة طبق الأصل من فيديو Dashboard V35 + شاشة إنشاء الفاتورة في التطبيق + إصلاح زر الصورة (يُستبدل بالإصدار وقت توليد الحزمة فيتجدد الكاش مع كل نشر Pages) */  /* ختم 121: إصلاحات التدقيق الخارجي (النسخ الاحتياطي/الاتساق/OIDC) — v120: فحص النسخة الذاتي + نسخة بعد التغيير (يُستبدل بالإصدار وقت توليد الحزمة فيتجدد الكاش مع كل نشر Pages) */   /* v154: الصلاحيات الحية لكل مستخدم — تجديد الغلاف */
const SHELL = ["/", "/icon.jpg", "/manifest.webmanifest"];
self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) =>
    Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
  ).then(() => self.clients.claim()));
});
/* ختم 135: قناة SKIP_WAITING — تسمح للصفحة بتنشيط عامل جديد بانتظار فوراً بدل انتظار إغلاق كل التبويبات */
self.addEventListener("message", (e) => {
  try { if (e.data === "SKIP_WAITING") self.skipWaiting(); } catch (err) {}
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET") return;
  /* تنزيل فاتورة PDF يُسلَّم للمتصفح الأصلي (أنبوب التنزيل المضمون — v100) */
  if (url.pathname === "/api/invoice/pdf") return;
  /* ختم 119: فحص النسخة يمر للشبكة دائماً بلا أي كاش — لو خُزّن version.json
     في الكاش لصار الفحص الذاتي يعرف نسخة قديمة من نفسه ويقتل التحديث نفسه */
  if (url.pathname === "/version.json") return;
  if (url.pathname.startsWith("/api/")) {
    e.respondWith(fetch(e.request).catch(() =>
      new Response(JSON.stringify({ok: false, error: "لا يوجد اتصال — أعد المحاولة عند رجوع الشبكة."}),
        {status: 503, headers: {"Content-Type": "application/json"}})));
    return;
  }
  // صفحات التطبيق: شبكة أولاً دائماً — التحديثات تظهر من أول تحديث، وعند الانقطاع آخر نسخة.
  if (e.request.mode === "navigate" || url.pathname === "/") {
    e.respondWith(
      fetch(e.request).then((res) => {
        if (res && res.status === 200 && url.origin === location.origin) {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(e.request, copy));
        }
        return res;
      }).catch(() => caches.match(e.request).then((h) => h || caches.match("/")))
    );
    return;
  }
  e.respondWith(
    caches.match(e.request).then((hit) => {
      const net = fetch(e.request).then((res) => {
        if (res && res.status === 200 && url.origin === location.origin) {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(e.request, copy));
        }
        return res;
      }).catch(() => hit);
      return hit || net;
    })
  );
});
/* v143: إشعارات الهاتف الخارجية — استقبال التنبيه الجماعي من الإدارة
   حتى والتطبيق مغلق، والضغط على الإشعار يفتح التطبيق. */
self.addEventListener("push", (e) => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (err) {
    try { d = { title: "🔔 تنبيه من الإدارة", body: e.data ? e.data.text() : "" }; } catch (err2) { d = {}; }
  }
  const title = d.title || "🔔 تنبيه من الإدارة";
  e.waitUntil(self.registration.showNotification(title, {
    body: d.body || "",
    tag: d.tag || "ceram-broadcast",
    dir: "rtl",
    lang: "ar",
    icon: "/icon.jpg",
    badge: "/icon.jpg",
    renotify: true,
    vibrate: [140, 70, 140],
    data: { url: d.url || "/" }
  }));
});
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || "/";
  e.waitUntil((async () => {
    let target = null;
    try {
      const cs = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
      for (const c of cs) {
        try { if ("focus" in c) { target = c; break; } } catch (err) {}
      }
    } catch (err) {}
    if (target) { try { return target.focus(); } catch (err) {} }
    try { return await self.clients.openWindow(url); } catch (err) {}
  })());
});

