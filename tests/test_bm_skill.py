"""
تيستات ديال الـ skill ديال BM Recovery (بلا نيتوورك، بلا داتا بيز).
    pip install pytest && python -m pytest -q tests
"""
import os
import sys
import types
from datetime import date, timedelta

os.environ.update(SCHEDULER="0", KEEP_AWAKE="0", DATABASE_URL="", BIRD_API_KEY="", ADMIN_ALIASES="MA.777",
                  ADMIN_WA="212600000111",
                  BM_TEAM_IDS="wa:212600000111,wa:212600000009",
                  BM_CODES="MASTER-CODE", BM_CLIENT_IDS="212600000999", ANTHROPIC_API_KEY="")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import app  # noqa: E402
import bm_skill  # noqa: E402
import shop  # noqa: E402


# ---------- fakes ----------
class Block(types.SimpleNamespace):
    def model_dump(self):
        d = dict(self.__dict__)
        return d


def text_msg(t):
    return types.SimpleNamespace(stop_reason="end_turn", content=[Block(type="text", text=t)])


def tool_msg(name, inp, tid="t1"):
    return types.SimpleNamespace(stop_reason="tool_use",
                                 content=[Block(type="tool_use", id=tid, name=name, input=inp)])


class FakeClaude:
    def __init__(self):
        self.script = []
        self.calls = []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        if not self.script:
            return text_msg("جواب")
        nxt = self.script.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


class Sent:
    def __init__(self):
        self.texts, self.docs = [], []


@pytest.fixture()
def env(monkeypatch):
    store = {}
    monkeypatch.setattr(app, "_mem", store, raising=False)
    fake = FakeClaude()
    sent = Sent()
    bm_skill.configure(kv=lambda k, d=None: store.get(k, d), kv_put=lambda k, v: store.__setitem__(k, v),
                       claude=fake, log=lambda t: None, transcribe=lambda data, fn: "صوت",
                       notify_team=app.bm_notify_team, send_to_client=app.bm_send_to_client)
    wa_out = sent.texts  # كلشي كيمشي لواتساب: (النمرة، النص)
    monkeypatch.setattr(app.WhatsAppChat, "text", lambda self, body: wa_out.append((str(self.to).lstrip("+"), body)))
    monkeypatch.setattr(app.WhatsAppChat, "document",
                        lambda self, data, fn: sent.docs.append((str(self.to).lstrip("+"), fn, len(data))))
    monkeypatch.setattr(app.WhatsAppChat, "photo",
                        lambda self, data, caption="": sent.docs.append((str(self.to).lstrip("+"), "photo", len(data))))
    monkeypatch.setattr(app, "send_text", lambda to, body: wa_out.append((to, body)))
    monkeypatch.setattr(app, "send_document", lambda to, data, fn: wa_out.append((to, "DOC " + fn)))
    stock = []  # ما بقاش ستوك فالبوت: كتبقى خاوية ديما
    drive_names = {}
    monkeypatch.setattr(shop, "probe_file", lambda fid: drive_names.get(fid, ("Pack-2-BM-Recovery-Premium-English-Arabic.zip", 1172939, None)))
    shop.configure(public_url="https://bot.test", log=lambda t: None)
    store["shop_files"] = {"2": "DRIVE_ID_PACK_1_xxxxxxxxxx", "3": "DRIVE_ID_PACK_2_xxxxxxxxxx"}
    fetched = []

    def fake_fetch(pid):
        fetched.append(pid)
        return b"PK" + pid.encode() * 200, shop.PRODUCTS[pid]["file"]
    monkeypatch.setattr(shop, "fetch_file", fake_fetch)
    return types.SimpleNamespace(store=store, claude=fake, sent=sent, stock=stock, wa=wa_out, fetched=fetched)


def P(user):
    """رقم تيست: 111 -> 212600000111 (111 هو الأدمين)."""
    return f"212600000{int(user):03d}"


def W(user):
    return f"wa:{P(user)}"


PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20


def say(user, text=None, photo=None, caption="", voice=None, chat_cls=None):
    m = {"_phone": P(user), "_bsuid": ""}
    if photo is not None:
        m.update(type="image", image={"id": "img", "caption": caption})
    elif voice is not None:
        m.update(type="audio", audio={"id": "v"})
    else:
        m.update(type="text", text={"body": text})
    app.handle_message(m, chat_cls=chat_cls, dl=lambda mid: (PNG, "image/png") if mid == "img" else (b"OggS" + b"0" * 10, "audio/ogg"))


def last_text(env, user=None):
    xs = [b for c, b in env.sent.texts if user is None or c == P(user)]
    return xs[-1] if xs else ""


# ---------- الوصول ----------
def test_stranger_gets_store_intro_and_no_ai(env):
    say(555, "salam")
    assert "RedBall Store" in last_text(env, 555)
    assert any("salam" in b for b in team_texts(env))  # الفريق كيتوصل بالميساج
    assert env.claude.calls == []


def test_wrong_code(env):
    say(555, "/bm NOPE-0000")
    assert "غير صحيح" in last_text(env)
    assert bm_skill.client_uid([W(555)]) is None


def test_generated_code_is_single_use(env):
    say(111, "/bm_code 2")
    codes = [l for l in last_text(env).splitlines() if l.startswith("BM-")]
    assert len(codes) == 2
    say(555, f"/bm {codes[0].lower()}")  # الحروف الصغار كيتقبلو
    assert "تم تفعيل" in last_text(env)
    assert bm_skill.client_uid([W(555)]) == W(555)
    say(556, f"/bm {codes[0]}")
    assert "استُعمل من قبل" in last_text(env)
    assert bm_skill.client_uid([W(556)]) is None


def test_env_master_code_and_env_client(env):
    say(557, "/bm master-code")
    assert "تم تفعيل" in last_text(env)
    assert bm_skill.client_uid([W(999)]) == W(999)  # BM_CLIENT_IDS


def test_too_many_attempts(env):
    for _ in range(11):
        say(558, "/bm WRONG")
    assert "محاولات كثيرة" in last_text(env)


# ---------- الكليان ما كيوصلوش للستوك ----------
def test_client_chat_uses_bm_tools_only(env):
    say(557, "/bm MASTER-CODE")
    say(557, "تبلوكا ليا البورتفوليو")
    assert env.stock == []
    call = env.claude.calls[-1]
    assert {t["name"] for t in call["tools"]} == {"send_pack", "save_case", "handoff_to_team"}
    assert "BM Recovery Blueprint" in call["system"][0]["text"]
    assert "Business Support Home" in call["system"][0]["text"]
    assert last_text(env, 557) == "جواب"


def test_send_pack_tool_sends_one_time_link(env):
    say(557, "/bm MASTER-CODE")
    env.claude.script = [tool_msg("send_pack", {"lang": "both"}), text_msg("ها هو")]
    say(557, "عطيني الميطود")
    msg = [b for c, b in env.sent.texts if c == P(557) and "/dl/" in b][-1]
    assert "الباك 2" in msg and "مرة واحدة" in msg
    tool_result = env.claude.calls[-1]["messages"][-1]["content"][0]
    assert tool_result["type"] == "tool_result" and "تصيفط" in tool_result["content"]
    assert env.sent.docs == []  # ما كاين حتى PDF كيتصيفط من الريبو


def test_save_case_and_deadline(env):
    say(557, "/bm MASTER-CODE")
    day = (date.today() - timedelta(days=10)).isoformat()
    env.claude.script = [tool_msg("save_case", {"asset_type": "personal_account", "asset_id": "123",
                                                "restricted_on": day}), text_msg("تحفظ")]
    say(557, "تسد ليا الحساب")
    say(557, "/case")
    assert "بقي 170 يوماً" in last_text(env, 557)
    # الملف كيدخل فالـ system ديال الجواب الجاي
    say(557, "شنو ندير؟")
    assert "123" in env.claude.calls[-1]["system"][1]["text"]


def test_photo_goes_to_claude_as_image(env):
    say(557, "/bm MASTER-CODE")
    say(557, photo=True, caption="هادا السكرين")
    blocks = env.claude.calls[-1]["messages"][-1]["content"]
    assert blocks[0]["type"] == "image" and blocks[0]["source"]["media_type"] == "image/png"
    assert env.stock == []


def test_history_is_kept_and_alternates(env):
    say(557, "/bm MASTER-CODE")
    say(557, "سلام")
    say(557, "عاوني")
    msgs = env.claude.calls[-1]["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]


def test_daily_limit(env, monkeypatch):
    monkeypatch.setattr(bm_skill, "BM_DAILY_LIMIT", 2)
    say(557, "/bm MASTER-CODE")
    for i in range(3):
        say(557, f"سؤال {i}")
    assert "وصلت إلى الحد" in last_text(env, 557)
    assert len(env.claude.calls) == 2


def test_ai_error_gives_friendly_message(env):
    say(557, "/bm MASTER-CODE")
    env.claude.script = [RuntimeError("secret key invalid")]
    say(557, "سلام")
    assert "خلل تقني" in last_text(env, 557)
    assert "secret" not in last_text(env, 557)


def test_voice(env):
    say(557, "/bm MASTER-CODE")
    say(557, voice=True)
    assert "🎤 صوت" in [b for _, b in env.sent.texts]
    assert env.claude.calls[-1]["messages"][-1]["content"][-1]["text"] == "صوت"


def test_revoke(env):
    say(557, "/bm MASTER-CODE")
    say(111, f"/bm_revoke {P(557)}")
    assert bm_skill.client_uid([W(557)]) is None
    say(557, "سلام")
    assert "RedBall Store" in last_text(env, 557)


# ---------- الأدمين ----------
def test_admin_plain_text_gets_help(env):
    say(111, "سلام")
    assert "ok RB-X" in last_text(env, 111) and "/bm_code" in last_text(env, 111)
    assert env.claude.calls == []


def test_staff_bm_mode_toggle(env):
    say(111, "/bm")
    say(111, "عندي كليان تبلوكا ليه الحساب الإعلاني")
    assert env.stock == [] and len(env.claude.calls) == 1
    say(111, "/reset")  # فوضع BM: كيمسح غير الهضرة ديال BM، ماشي الستوك
    assert env.stock == []
    say(111, "/bm off")
    calls = len(env.claude.calls)
    say(111, "سلام")
    assert len(env.claude.calls) == calls and "/orders" in last_text(env, 111)


def test_staff_clients_list(env):
    say(557, "/bm MASTER-CODE")
    say(111, "/bm_clients")
    assert W(557) in last_text(env, 111)


# ---------- Gumroad ----------
class R:
    def __init__(self, code, js):
        self.status_code, self._js = code, js

    def json(self):
        return self._js


def test_gumroad_license(env, monkeypatch):
    monkeypatch.setattr(bm_skill, "GUMROAD_PRODUCT_ID", "prod123")
    seen = {}

    def post(url, data=None, timeout=None):
        seen.update(data)
        key = data["license_key"]
        if key == "GOOD":
            return R(200, {"success": True, "uses": 1, "purchase": {}})
        if key == "REFUNDED":
            return R(200, {"success": True, "uses": 1, "purchase": {"refunded": True}})
        if key == "OVERUSED":
            return R(200, {"success": True, "uses": 5, "purchase": {}})
        if key == "DOWN":
            raise bm_skill.requests.ConnectionError("x")
        return R(404, {"success": False})

    monkeypatch.setattr(bm_skill.requests, "post", post)
    say(601, "/bm GOOD")
    assert "تم تفعيل" in last_text(env, 601) and seen["product_id"] == "prod123"
    for uid, key, want in ((602, "REFUNDED", "غير صحيح"), (603, "OVERUSED", "غير صحيح"),
                           (604, "DOWN", "أعد المحاولة"), (605, "XXXX", "غير صحيح")):
        say(uid, f"/bm {key}")
        assert want in last_text(env, uid), key


# ---------- واتساب ----------
def test_whatsapp_client_flow(env, monkeypatch):
    out = []

    class FakeWA:
        def __init__(self, to):
            self.to, self.key = to, f"wa{to}"

        def text(self, body):
            out.append(("text", body))

        def document(self, data, fn):
            out.append(("doc", fn))

        def choices(self, body, options):
            self.text(body)

        def typing(self):
            pass

    wa = lambda body, phone: app.handle_message(  # noqa: E731
        {"type": "text", "text": {"body": body}, "_phone": phone, "_bsuid": ""}, chat_cls=FakeWA)
    wa("salam", "212611111111")
    assert "مرحباً بك" in out[-1][1]  # المتجر: كيوصل للفريق، ماشي رفض
    assert any("salam" in b for b in team_texts(env))
    wa("/bm MASTER-CODE", "212611111111")
    assert "تم تفعيل" in out[-1][1]
    env.claude.script = [tool_msg("send_pack", {"lang": "arabic"}), text_msg("ها هو")]
    wa("بغيت الـ PDF", "212611111111")
    assert any(k == "text" and "https://bot.test/dl/" in b for k, b in out)
    wa("/orders", "212600000009")  # الأدمين فواتساب (BM_TEAM_IDS)
    assert "ما كاين حتى طلب" in out[-1][1]


def test_pdf_mime(monkeypatch):
    assert app.file_mime("a.pdf") == "application/pdf"
    assert app.file_mime("INV.xlsx") == app.XLSX_MIME
    got = {}

    class Resp:
        ok = True

        def raise_for_status(self):
            pass

        def json(self):
            return {"id": "m"}

    def post(url, data=None, files=None, timeout=None, **kw):
        if files:
            got["mime"] = files["file"][2]
        return Resp()

    monkeypatch.setattr(app.requests, "post", post)
    app.send_document("212600000001", b"%PDF-1.4", "x.pdf")
    assert got["mime"] == "application/pdf"
    app.send_document("212600000001", b"PK", "INV.xlsx")
    assert got["mime"] == app.XLSX_MIME


def test_knowledge_links_are_official():
    import re
    links = re.findall(r"(?:[a-z0-9-]+\.)+(?:com|net)[^\s،)]*", bm_skill.KNOWLEDGE)
    assert links
    for link in links:
        assert link.split("/")[0].endswith(("facebook.com", "meta.com")), link


# ---------- الفريق (الباك 2) ----------
def test_non_admin_has_no_admin_commands(env):
    say(222, "/bm_code 3")
    say(222, "/bm_clients")
    say(222, "/orders")
    assert not any("BM-" in b or "الكليان المفعلين" in b for _, b in env.sent.texts)
    assert "RedBall Store" in last_text(env, 222)


def team_texts(env):
    return [b for c, b in env.sent.texts if c == P(111)]


def test_handoff_forward_reply_and_release(env):
    say(557, "/bm MASTER-CODE")
    env.claude.script = [tool_msg("handoff_to_team", {"summary": "BM 123 restricted, review completed",
                                                     "priority": "urgent"}), text_msg("دوزت الملف للفريق")]
    say(557, "بغيت الفريق يتكلف")
    note = team_texts(env)[-1]
    assert W(557) in note and "URGENT" in note and f"/bm_reply {W(557)}" in note
    assert ("212600000009", note) in env.wa  # عضو الفريق فواتساب حتى هو توصل
    calls = len(env.claude.calls)
    say(557, "ها هو الـ ID ديال الحساب الإعلاني: 456")
    say(557, "واش كاين جديد؟")
    assert len(env.claude.calls) == calls  # ما كيمشيش للـ AI
    assert any("456" in b for b in team_texts(env))
    acks = [b for c, b in env.sent.texts if c == P(557) and "وصلت رسالتك إلى الفريق" in b]
    assert len(acks) == 1
    say(557, photo=True)
    assert (P(111), "photo", 28) in env.sent.docs
    say(111, "/bm_cases")
    assert W(557) in last_text(env, 111)
    say(111, f"/bm_reply {W(557)} صيفط ليا سكرين ديال Security Center")
    assert last_text(env, 557) == "👤 الفريق: صيفط ليا سكرين ديال Security Center"
    say(111, f"/bm_done {W(557)}")
    assert "عدت الآن إلى المساعد" in last_text(env, 557)
    say(557, "سؤال جديد")
    assert len(env.claude.calls) == calls + 1
    assert bm_skill.get_case(W(557))["status"] == "team"


def test_admin_test_mode_does_not_handoff(env):
    say(111, "/bm")
    env.claude.script = [tool_msg("handoff_to_team", {"summary": "test"}), text_msg("ok")]
    say(111, "بغيت الفريق")
    res = env.claude.calls[-1]["messages"][-1]["content"][0]["content"]
    assert "وضع التجربة" in res
    assert not bm_skill.in_team("staff:" + W(111))


def test_team_reply_reaches_whatsapp_client(env):
    wa = lambda body, phone: app.handle_message(  # noqa: E731
        {"type": "text", "text": {"body": body}, "_phone": phone, "_bsuid": ""})
    wa("/bm MASTER-CODE", "212622222222")
    bm_skill.handoff("wa:212622222222", "test")
    wa("عاوني", "212622222222")
    say(111, "/bm_reply wa:212622222222 مرحبا، أنا من الفريق")
    assert ("212622222222", "👤 الفريق: مرحبا، أنا من الفريق") in env.wa


def test_unknown_reply_target(env):
    say(111, "/bm_reply wa:000 hello")
    assert "ما لقيتش" in last_text(env, 111)


# ---------- المتجر: الطلب ← الموافقة ← رابط مرة وحدة ----------
ORDER_MSG = ("طلب جديد RB-K7Q2ZX\nالاسم: Yassine\nالبريد: y@example.com\n"
             "المنتجات: الباك 1 · استرجع حسابك الإعلاني بنفسك (#2)، الباك 2 · فريقنا يتكفّل بحالتك (#3)\n"
             "الإجمالي: 448 د.م.\nطريقة الدفع: CIH Bank\nأرفقت لقطة شاشة تأكيد الدفع.")


def wa_msg(env, body=None, phone="212633333333", image=False):
    m = {"_phone": phone, "_bsuid": ""}
    if image:
        m.update(type="image", image={"id": "img1"})
    else:
        m.update(type="text", text={"body": body})
    app.handle_message(m, dl=lambda mid: (b"\x89PNG\r\n\x1a\n" + b"0" * 30, "image/png"))


def wa_texts(env, phone="212633333333"):
    return [b for to, b in env.wa if to == phone]


def links_in(text):
    import re
    return re.findall(r"https://bot\.test/dl/([A-Za-z0-9_-]+)", text)


def test_order_flow_end_to_end(env):
    wa_msg(env, ORDER_MSG)
    assert "وصلنا طلبك RB-K7Q2ZX" in wa_texts(env)[-1]
    note = team_texts(env)[-1]
    assert "RB-K7Q2ZX" in note and "ok_RBK7Q2ZX" in note and "448" in note and "wa:212633333333" in note
    wa_msg(env, image=True)  # سكرين ديال التحويل
    assert (P(111), "photo", 38) in env.sent.docs
    assert "لقطة الشاشة" in wa_texts(env)[-1]
    assert env.claude.calls == [] and env.stock == []
    say(222, "/ok_RBK7Q2ZX")  # خدام ديال الستوك ماشي أدمين: ما كيقدرش
    assert shop._order("RB-K7Q2ZX")["status"] == "pending"
    say(111, "/ok_RBK7Q2ZX")
    assert "تصيفطو 2 رابط" in last_text(env, 111)
    msg = wa_texts(env)[-1]
    toks = links_in(msg)
    assert len(toks) == 2 and "مرة واحدة" in msg and "الدعم المميز" in msg
    assert bm_skill.client_uid(["wa:212633333333"]) == "wa:212633333333"  # الباك 2 فعّل الدعم
    c = app.app.test_client()
    r = c.get(f"/dl/{toks[0]}")
    assert r.status_code == 200 and "تحميل الملف" in r.get_data(as_text=True)
    assert env.fetched == []  # المعاينة ما كتحرقش الرابط
    r = c.post(f"/dl/{toks[0]}")
    assert r.status_code == 200 and r.data.startswith(b"PK2") and "attachment" in r.headers["Content-Disposition"]
    assert r.headers["Content-Type"] == "application/zip"
    r = c.post(f"/dl/{toks[0]}")
    assert r.status_code == 410 and "مرة واحدة" in r.get_data(as_text=True)
    assert c.get(f"/dl/{toks[0]}").status_code == 410
    assert c.post(f"/dl/{toks[1]}").data.startswith(b"PK3")
    assert any("⬇️" in b for b in team_texts(env))
    say(111, "/link_RBK7Q2ZX")
    assert len(links_in(wa_texts(env)[-1])) == 2


def test_drive_error_keeps_link(env, monkeypatch):
    wa_msg(env, ORDER_MSG)
    say(111, "/ok RB-K7Q2ZX")
    tok = links_in(wa_texts(env)[-1])[0]

    def boom(pid):
        raise RuntimeError("drive 500")
    monkeypatch.setattr(shop, "fetch_file", boom)
    c = app.app.test_client()
    assert c.post(f"/dl/{tok}").status_code == 503
    monkeypatch.setattr(shop, "fetch_file", lambda pid: (b"PKok" * 50, shop.PRODUCTS[pid]["file"]))
    assert c.post(f"/dl/{tok}").status_code == 200


def test_expired_and_bad_links(env, monkeypatch):
    tok = shop.make_link("2", "wa:1", "RB-X")[len("https://bot.test/dl/"):]
    env.store[f"dl:{tok}"]["expires"] = 0
    c = app.app.test_client()
    assert c.post(f"/dl/{tok}").status_code == 410
    assert c.get("/dl/nope").status_code == 404
    assert c.get("/dl/../../etc").status_code == 404


def test_reject_and_unknown_items(env):
    wa_msg(env, "طلب جديد RB-ABCD12\nالمنتجات: شي حاجة\nالإجمالي: 99 د.م.")
    say(111, "/ok RB-ABCD12")
    assert "ما فيهش منتجات" in last_text(env, 111)
    say(111, "/ok RB-ABCD12 2")
    assert len(links_in(wa_texts(env)[-1])) == 1
    wa_msg(env, ORDER_MSG, phone="212644444444")
    say(111, "/no_RBK7Q2ZX التحويل ما وصلش")
    assert "لم نجد" in wa_texts(env, "212644444444")[-1]
    assert shop._order("RB-K7Q2ZX")["status"] == "rejected"


def test_order_by_names_without_ids(env):
    p = shop.parse_order("طلب جديد RB-ZZ99AA\nالمنتجات: الباك 2 · فريقنا يتكفّل بحالتك\nالإجمالي: 349 د.م.")
    assert p["items"] == ["3"] and p["total"] == "349 د.م."


def test_order_id_from_another_number(env):
    wa_msg(env, ORDER_MSG)
    wa_msg(env, ORDER_MSG, phone="212655555555")
    assert "مسجل من رقم آخر" in wa_texts(env, "212655555555")[-1]


def test_missing_file_is_reported(env):
    env.store["shop_files"] = {"2": "DRIVE_ID_PACK_1_xxxxxxxxxx"}
    wa_msg(env, ORDER_MSG)
    say(111, "/ok RB-K7Q2ZX")
    assert "ما كاينش فيشي" in last_text(env, 111)
    assert "سنرسل لك هنا قريباً" in wa_texts(env)[-1]


def test_shop_file_command_and_drive_ids(env):
    say(111, "/shop_file 3 https://drive.google.com/file/d/1L8pnonuQ3lM4dWKM9CZRlB9KWhtbQt26/view?usp=drivesdk")
    assert env.store["shop_files"]["3"] == "1L8pnonuQ3lM4dWKM9CZRlB9KWhtbQt26"
    assert shop.drive_id("https://drive.google.com/uc?export=download&id=1-Epjb0YCboBQWfLqrv06a2eVYGqc7fNF") == \
        "1-Epjb0YCboBQWfLqrv06a2eVYGqc7fNF"
    assert "✅ #3" in last_text(env, 111) and "Pack-2-BM-Recovery" in last_text(env, 111)
    say(111, "/shop_files")
    assert "#3" in last_text(env, 111)
    say(111, "/orders")
    assert "ما كاين" in last_text(env, 111)


def test_general_inquiry_ack_once(env):
    wa_msg(env, "شحال الثمن؟")
    wa_msg(env, "واش كاين؟")
    acks = [b for b in wa_texts(env) if "مرحباً بك" in b]
    assert len(acks) == 1
    assert sum("شحال الثمن" in b or "واش كاين" in b for b in team_texts(env)) == 2
    say(111, "/bm_reply wa:212633333333 الثمن 99 د.م.")
    assert wa_texts(env)[-1] == "👤 الفريق: الثمن 99 د.م."


def test_telegram_is_gone(env, monkeypatch):
    c = app.app.test_client()
    assert c.post("/telegram", json={"message": {"text": "hi"}}).status_code == 404
    src = open(os.path.join(os.path.dirname(app.__file__), "app.py")).read().lower()
    assert "telegram" not in src and "api.telegram.org" not in src
    monkeypatch.setattr(app, "BM_TEAM_IDS", ["tg:1028612318"])  # إعداد قديم فـ Render: كيتجاهل
    assert app.bm_team_targets() == ["wa:212600000111"]  # ADMIN_WA
    assert '"ADMIN_WA", "212708761238"' in open(os.path.join(os.path.dirname(app.__file__), "app.py")).read()


def test_no_stock_features_left():
    src = open(os.path.join(os.path.dirname(app.__file__), "app.py")).read()
    for gone in ("process_inventory", "openpyxl", "consumption", "fb_post", "nemotron", "/dash", "/agent/ask"):
        assert gone not in src, gone


# ---------- واتساب: الشات مسدود من بعد 24 ساعة (Bird 422 E15044) ----------
class BirdResp:
    def __init__(self, code, text=""):
        self.status_code, self.text, self.ok = code, text, code < 300


@pytest.fixture()
def bird(env, monkeypatch):
    out, closed = [], set()

    def send(to, content):
        n = app.norm_phone(to)
        if n in closed:
            return BirdResp(422, '{"code":"E15044","message":"customer service window is closed"}')
        out.append((n, content))
        return BirdResp(202)
    monkeypatch.setattr(app, "BIRD_API_KEY", "bk_test")
    monkeypatch.setattr(app, "bird_send", send)
    return types.SimpleNamespace(out=out, closed=closed,
                                 texts=lambda n: [_body(c) for to, c in out if to == n and _body(c)])


def _body(c):
    return (c.get("text") or {}).get("body") or (c.get("interactive") or {}).get("body_text") or ""


def test_admin_window_closed_keeps_notifications_until_admin_writes(env, bird):
    bird.closed.add(P(111))  # الأدمين ما كتب للبوت فـ 24 ساعة
    wa_msg(env, ORDER_MSG)
    wa_msg(env, image=True)
    assert "وصلنا طلبك RB-K7Q2ZX" in wa_texts(env)[-2]  # الكليان تجاوب عادي
    assert any("RB-K7Q2ZX" in b for b in bird.texts("212600000009"))  # العضو الآخر توصل
    q = env.store[f"outbox:{P(111)}"]
    assert len(q) == 2 and "RB-K7Q2ZX" in q[0]["t"] and q[1].get("m")
    bird.closed.clear()
    say(111, "salam")  # الأدمين كتب: الشات تحل
    got = [b for c, b in env.sent.texts if c == P(111)]
    assert "📬 وصلو 2" in got[0] and any("ok_RBK7Q2ZX" in b for b in got)
    assert (P(111), "photo", 38) in env.sent.docs
    assert not any("/bm_code" in b for b in got)  # ما كيزيدش الـ help من بعد الإشعارات
    assert env.store[f"outbox:{P(111)}"] == []
    say(111, "salam")
    assert "ok RB-X" in last_text(env, 111)  # ميساج عادي من بعد: الـ help


def test_customer_window_closed_links_wait_for_customer(env, bird):
    bird_chat = lambda to: app.BirdChat(to)  # noqa: E731
    say(633, ORDER_MSG, chat_cls=bird_chat)
    assert any("وصلنا طلبك" in b for b in bird.texts(P(633)))
    bird.closed.add(P(633))  # فاتو 24 ساعة قبل ما الأدمين يوافق
    say(111, "/ok_RBK7Q2ZX")
    assert shop._order("RB-K7Q2ZX")["status"] == "paid"
    assert "⏳" in last_text(env, 111) and P(633) in last_text(env, 111)
    assert len(env.store[f"outbox:{P(633)}"]) == 1
    bird.closed.clear()
    say(633, "واش كاين جديد؟", chat_cls=bird_chat)
    msgs = bird.texts(P(633))
    assert any(len(links_in(b)) == 2 for b in msgs)
    assert env.store[f"outbox:{P(633)}"] == []


def test_admin_username_without_number(env, bird):
    """الأدمين كيكتب من اليوزر ديالو (BSUID بلا نمرة): كيتعرف كأدمين، والإشعارات كتمشي ليه تما."""
    app.handle_message({"_phone": "", "_bsuid": "MA.777", "type": "text", "text": {"body": "salam"}})
    assert any("ok RB-X" in b for c, b in env.sent.texts if c == "MA.777")
    wa_msg(env, ORDER_MSG)
    sent = [c for to, c in bird.out if to == "MA.777" and "interactive" in c]
    assert sent and "RB-K7Q2ZX" in sent[-1]["interactive"]["body_text"]
    btns = sent[-1]["interactive"]["buttons"]
    assert [x["quick_reply"]["slug"] for x in btns] == ["/ok_RBK7Q2ZX", "/no_RBK7Q2ZX"]


def test_confirm_without_slash_and_button_tap(env):
    wa_msg(env, ORDER_MSG)
    say(111, "ok_RBK7Q2ZX")  # بلا /
    assert "تصيفطو 2 رابط" in last_text(env, 111)
    say(111, "/ok_RBK7Q2ZX")  # ضغطة ثانية على البوطونة: ما كيعاودش يصيفط
    assert "مأكد من قبل" in last_text(env, 111)
    assert sum(len(links_in(b)) for b in wa_texts(env)) == 2
    say(111, "ok")  # كلمة عادية: ما كتأكد والو
    assert "ok" != last_text(env, 111)


def test_problems_are_reported_to_admin(env, monkeypatch):
    wa_msg(env, ORDER_MSG)

    def boom(route, text):
        raise RuntimeError("Bird 500: upstream error")
    monkeypatch.setitem(bm_skill._ctx, "send_to_client", boom)
    say(111, "ok RB-K7Q2ZX")
    assert "❌ RB-K7Q2ZX" in last_text(env, 111) and "Bird 500" in last_text(env, 111) and "link_RBK7Q2ZX" in last_text(env, 111)
    assert shop._order("RB-K7Q2ZX")["status"] == "paid"
    monkeypatch.setitem(bm_skill._ctx, "send_to_client", app.bm_send_to_client)
    say(111, "link_RBK7Q2ZX")
    tok = links_in(wa_texts(env)[-1])[0]
    monkeypatch.setattr(shop, "fetch_file", lambda pid: (_ for _ in ()).throw(RuntimeError("drive 403")))
    c = app.app.test_client()
    assert c.post(f"/dl/{tok}").status_code == 503
    assert "drive 403" in team_texts(env)[-1]
    c.post(f"/dl/{tok}")  # نفس المشكل: ما كيعاودش يعلم
    assert sum("drive 403" in b for b in team_texts(env)) == 1


def test_shop_file_refuses_wrong_or_private_files(env, monkeypatch):
    """بحال اللي وقع: فيشي Excel تربط بالباك 2 بالغلط، وما كانش مشارك."""
    monkeypatch.setattr(shop, "probe_file", lambda fid: ("Pack  3 Gestion Restaurant Cafe.xlsx", 20859, None))
    say(111, "/shop_file 3 https://drive.google.com/file/d/1i-_IVpQJWZc1UYXGHhA5HDwbqQt-Yqyp/view")
    assert "ما ربطتش #3" in last_text(env, 111) and ".xlsx" in last_text(env, 111) and "#1 Pack Gestion" in last_text(env, 111)
    assert env.store["shop_files"]["3"] == "DRIVE_ID_PACK_2_xxxxxxxxxx"
    monkeypatch.setattr(shop, "probe_file", lambda fid: (None, 0, "الفيشي ما مشاركش"))
    say(111, "/shop_file 1 https://drive.google.com/file/d/1mtS58wcxKzCyK9W5xfb5rW4y3DEIjXdd/view")
    assert "ما مشاركش" in last_text(env, 111) and "1" not in env.store["shop_files"]
    monkeypatch.setattr(shop, "probe_file", lambda fid: ("Pack-Gestion-Restaurant-Cafe.zip", 74758, None))
    say(111, "/shop_file 1 https://drive.google.com/file/d/1mtS58wcxKzCyK9W5xfb5rW4y3DEIjXdd/view")
    assert "✅ #1" in last_text(env, 111) and env.store["shop_files"]["1"] == "1mtS58wcxKzCyK9W5xfb5rW4y3DEIjXdd"
    say(111, "/shop_file 3 https://drive.google.com/file/d/1mtS58wcxKzCyK9W5xfb5rW4y3DEIjXdd/view")
    assert "مربوط ديجا بـ #1" in last_text(env, 111)
    say(111, "/shop_file 9 https://drive.google.com/file/d/1mtS58wcxKzCyK9W5xfb5rW4y3DEIjXdd/view")
    assert "ما كاينش هاد المنتج" in last_text(env, 111)


def test_probe_file_reads_drive_headers(monkeypatch):
    class R:
        def __init__(self, code, ctype, cd=""):
            self.status_code, self.headers = code, {"Content-Type": ctype, "Content-Disposition": cd, "Content-Length": "74758"}

        def close(self):
            pass
    monkeypatch.setattr(shop.requests, "get", lambda *a, **k: R(200, "application/octet-stream",
                                                               'attachment; filename="Pack-Gestion-Restaurant-Cafe.zip"'))
    assert shop.probe_file("x") == ("Pack-Gestion-Restaurant-Cafe.zip", 74758, None)
    monkeypatch.setattr(shop.requests, "get", lambda *a, **k: R(200, "text/html; charset=utf-8"))
    assert "ما مشاركش" in shop.probe_file("x")[2]
