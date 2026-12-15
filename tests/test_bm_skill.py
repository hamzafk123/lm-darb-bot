"""
تيستات ديال الـ skill ديال BM Recovery (بلا نيتوورك، بلا داتا بيز).
    pip install pytest && python -m pytest -q tests
"""
import os
import sys
import types
from datetime import date, timedelta

os.environ.update(SCHEDULER="0", KEEP_AWAKE="0", TELEGRAM_TOKEN="", DATABASE_URL="",
                  ALLOWED_TELEGRAM_IDS="111,222", ALLOWED_NUMBERS="212600000001,212600000009",
                  BM_TEAM_IDS="tg:111,wa:212600000009",
                  BM_CODES="MASTER-CODE", BM_CLIENT_IDS="999", ANTHROPIC_API_KEY="")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import app  # noqa: E402
import bm_skill  # noqa: E402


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
    monkeypatch.setattr(app.TelegramChat, "text", lambda self, body: sent.texts.append((self.chat_id, body)))
    monkeypatch.setattr(app.TelegramChat, "document",
                        lambda self, data, fn: sent.docs.append((self.chat_id, fn, len(data))))
    monkeypatch.setattr(app.TelegramChat, "typing", lambda self: None)
    monkeypatch.setattr(app.TelegramChat, "photo", lambda self, data, caption="": sent.docs.append((self.chat_id, "photo", len(data))))
    wa_out = []
    monkeypatch.setattr(app, "send_text", lambda to, body: wa_out.append((to, body)))
    monkeypatch.setattr(app, "send_document", lambda to, data, fn: wa_out.append((to, "DOC " + fn)))
    stock = []
    monkeypatch.setattr(app, "on_chat", lambda ch, text: stock.append(text))
    monkeypatch.setattr(app, "delete_data", lambda ch, what: stock.append(("DELETE", what)))
    monkeypatch.setattr(app, "tg_download", lambda fid: b"\x89PNG\r\n\x1a\n" + b"0" * 20)
    return types.SimpleNamespace(store=store, claude=fake, sent=sent, stock=stock, wa=wa_out)


def tg(user, text=None, **extra):
    m = {"message_id": 1, "chat": {"id": int(user)}, "from": {"id": int(user)}}
    if text is not None:
        m["text"] = text
    m.update(extra)
    app.handle_telegram(m)


def last_text(env, user=None):
    xs = [b for c, b in env.sent.texts if user is None or c == int(user)]
    return xs[-1] if xs else ""


# ---------- الوصول ----------
def test_stranger_rejected_with_hint_and_no_ai(env):
    tg(555, "salam")
    assert "ما عندكش الحق" in last_text(env)
    assert "/bm" in last_text(env)
    assert env.claude.calls == []


def test_wrong_code(env):
    tg(555, "/bm NOPE-0000")
    assert "ماشي صحيح" in last_text(env)
    assert bm_skill.client_uid(["tg:555"]) is None


def test_generated_code_is_single_use(env):
    tg(111, "/bm_code 2")
    codes = [l for l in last_text(env).splitlines() if l.startswith("BM-")]
    assert len(codes) == 2
    tg(555, f"/bm {codes[0].lower()}")  # الحروف الصغار كيتقبلو
    assert "تفعّل" in last_text(env)
    assert bm_skill.client_uid(["tg:555"]) == "tg:555"
    tg(556, f"/bm {codes[0]}")
    assert "تستعمل من قبل" in last_text(env)
    assert bm_skill.client_uid(["tg:556"]) is None


def test_env_master_code_and_env_client(env):
    tg(557, "/bm master-code")
    assert "تفعّل" in last_text(env)
    assert bm_skill.client_uid(["tg:999"]) == "tg:999"  # BM_CLIENT_IDS


def test_too_many_attempts(env):
    for _ in range(11):
        tg(558, "/bm WRONG")
    assert "بزاف ديال المحاولات" in last_text(env)


# ---------- الكليان ما كيوصلوش للستوك ----------
def test_client_chat_uses_bm_tools_only(env):
    tg(557, "/bm MASTER-CODE")
    tg(557, "تبلوكا ليا البورتفوليو")
    assert env.stock == []
    call = env.claude.calls[-1]
    assert {t["name"] for t in call["tools"]} == {"send_pack", "save_case", "handoff_to_team"}
    assert "BM Recovery Blueprint" in call["system"][0]["text"]
    assert "Business Support Home" in call["system"][0]["text"]
    assert last_text(env, 557) == "جواب"


def test_client_stock_commands_never_run(env):
    tg(557, "/bm MASTER-CODE")
    for c in ("/reset", "/reset_inv", "/3sa", "/speed", "/wolof"):
        tg(557, c)
    assert env.stock == []


def test_send_pack_tool_sends_both_pdfs(env):
    tg(557, "/bm MASTER-CODE")
    env.claude.script = [tool_msg("send_pack", {"lang": "both"}), text_msg("ها هوما")]
    tg(557, "عطيني الميطود")
    names = [d[1] for d in env.sent.docs]
    assert names == ["The-BM-Recovery-Blueprint-English.pdf", "The-BM-Recovery-Blueprint-Arabic.pdf"]
    assert all(d[2] > 100_000 for d in env.sent.docs)
    tool_result = env.claude.calls[-1]["messages"][-1]["content"][0]
    assert tool_result["type"] == "tool_result" and "تصيفط" in tool_result["content"]


def test_save_case_and_deadline(env):
    tg(557, "/bm MASTER-CODE")
    day = (date.today() - timedelta(days=10)).isoformat()
    env.claude.script = [tool_msg("save_case", {"asset_type": "personal_account", "asset_id": "123",
                                                "restricted_on": day}), text_msg("تحفظ")]
    tg(557, "تسد ليا الحساب")
    tg(557, "/case")
    assert "باقي 170 يوم" in last_text(env, 557)
    # الملف كيدخل فالـ system ديال الجواب الجاي
    tg(557, "شنو ندير؟")
    assert "123" in env.claude.calls[-1]["system"][1]["text"]


def test_photo_goes_to_claude_as_image(env):
    tg(557, "/bm MASTER-CODE")
    tg(557, photo=[{"file_id": "x"}], caption="هادا السكرين")
    blocks = env.claude.calls[-1]["messages"][-1]["content"]
    assert blocks[0]["type"] == "image" and blocks[0]["source"]["media_type"] == "image/png"
    assert env.stock == []


def test_history_is_kept_and_alternates(env):
    tg(557, "/bm MASTER-CODE")
    tg(557, "سلام")
    tg(557, "عاوني")
    msgs = env.claude.calls[-1]["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]


def test_daily_limit(env, monkeypatch):
    monkeypatch.setattr(bm_skill, "BM_DAILY_LIMIT", 2)
    tg(557, "/bm MASTER-CODE")
    for i in range(3):
        tg(557, f"سؤال {i}")
    assert "وصلتي" in last_text(env, 557)
    assert len(env.claude.calls) == 2


def test_ai_error_gives_friendly_message(env):
    tg(557, "/bm MASTER-CODE")
    env.claude.script = [RuntimeError("secret key invalid")]
    tg(557, "سلام")
    assert "مشكل تقني" in last_text(env, 557)
    assert "secret" not in last_text(env, 557)


def test_voice(env):
    tg(557, "/bm MASTER-CODE")
    tg(557, voice={"file_id": "v"})
    assert "🎤 صوت" in [b for _, b in env.sent.texts]
    assert env.claude.calls[-1]["messages"][-1]["content"][-1]["text"] == "صوت"


def test_revoke(env):
    tg(557, "/bm MASTER-CODE")
    tg(111, "/bm_revoke 557")
    assert bm_skill.client_uid(["tg:557"]) is None
    tg(557, "سلام")
    assert "ما عندكش الحق" in last_text(env, 557)


# ---------- الأدمين ----------
def test_staff_normal_flow_untouched(env):
    tg(111, "شحال باقي ديال الفرماج؟")
    assert env.stock == ["شحال باقي ديال الفرماج؟"]
    assert env.claude.calls == []


def test_staff_bm_mode_toggle(env):
    tg(111, "/bm")
    tg(111, "عندي كليان تبلوكا ليه الحساب الإعلاني")
    assert env.stock == [] and len(env.claude.calls) == 1
    tg(111, "/reset")  # فوضع BM: كيمسح غير الهضرة ديال BM، ماشي الستوك
    assert env.stock == []
    tg(111, "/bm off")
    tg(111, "الستوك")
    assert env.stock == ["الستوك"]


def test_staff_clients_list(env):
    tg(557, "/bm MASTER-CODE")
    tg(111, "/bm_clients")
    assert "tg:557" in last_text(env, 111)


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
    tg(601, "/bm GOOD")
    assert "تفعّل" in last_text(env, 601) and seen["product_id"] == "prod123"
    for uid, key, want in ((602, "REFUNDED", "ماشي صحيح"), (603, "OVERUSED", "ماشي صحيح"),
                           (604, "DOWN", "عاود من بعد"), (605, "XXXX", "ماشي صحيح")):
        tg(uid, f"/bm {key}")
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

        def typing(self):
            pass

    wa = lambda body, phone: app.handle_message(  # noqa: E731
        {"type": "text", "text": {"body": body}, "_phone": phone, "_bsuid": ""}, chat_cls=FakeWA)
    wa("salam", "212611111111")
    assert "ما عندكش الحق" in out[-1][1] and "/bm" in out[-1][1]
    wa("/bm MASTER-CODE", "212611111111")
    assert "تفعّل" in out[-1][1]
    env.claude.script = [tool_msg("send_pack", {"lang": "arabic"}), text_msg("ها هو")]
    wa("بغيت الـ PDF", "212611111111")
    assert ("doc", "The-BM-Recovery-Blueprint-Arabic.pdf") in out
    assert env.stock == []
    wa("الستوك", "212600000001")  # الأدمين ديال واتساب
    assert env.stock == ["الستوك"]


def test_pdf_mime(monkeypatch):
    assert app.file_mime("a.pdf") == "application/pdf"
    assert app.file_mime("INV.xlsx") == app.XLSX_MIME
    got = {}

    class Resp:
        ok = True

        def raise_for_status(self):
            pass

        def json(self):
            return {"result": {"document": {"file_id": "f"}}}

    def post(url, data=None, files=None, timeout=None, **kw):
        got["mime"] = files["document"][2]
        return Resp()

    monkeypatch.setattr(app.requests, "post", post)
    app.TelegramChat(1).document(b"%PDF-1.4", "x.pdf")
    assert got["mime"] == "application/pdf"
    app.TelegramChat(1).document(b"PK", "INV.xlsx")
    assert got["mime"] == app.XLSX_MIME


def test_knowledge_links_are_official():
    import re
    links = re.findall(r"(?:[a-z0-9-]+\.)+(?:com|net)[^\s،)]*", bm_skill.KNOWLEDGE)
    assert links
    for link in links:
        assert link.split("/")[0].endswith(("facebook.com", "meta.com")), link


# ---------- الفريق (الباك 2) ----------
def test_non_admin_staff_has_no_bm_commands(env):
    tg(222, "/bm_code 3")
    tg(222, "/bm")
    assert env.stock == ["/bm_code 3", "/bm"]
    assert not any("BM-" in b for _, b in env.sent.texts)


def team_texts(env):
    return [b for c, b in env.sent.texts if c == 111]


def test_handoff_forward_reply_and_release(env):
    tg(557, "/bm MASTER-CODE")
    env.claude.script = [tool_msg("handoff_to_team", {"summary": "BM 123 restricted, review completed",
                                                     "priority": "urgent"}), text_msg("دوزت الملف للفريق")]
    tg(557, "بغيت الفريق يتكلف")
    note = team_texts(env)[-1]
    assert "tg:557" in note and "URGENT" in note and "/bm_reply tg:557" in note
    assert ("212600000009", note) in env.wa  # عضو الفريق فواتساب حتى هو توصل
    calls = len(env.claude.calls)
    tg(557, "ها هو الـ ID ديال الحساب الإعلاني: 456")
    tg(557, "واش كاين جديد؟")
    assert len(env.claude.calls) == calls  # ما كيمشيش للـ AI
    assert any("456" in b for b in team_texts(env))
    acks = [b for c, b in env.sent.texts if c == 557 and "وصل للفريق" in b]
    assert len(acks) == 1
    tg(557, photo=[{"file_id": "p"}])
    assert (111, "photo", 28) in env.sent.docs
    tg(111, "/bm_cases")
    assert "tg:557" in last_text(env, 111)
    tg(111, "/bm_reply tg:557 صيفط ليا سكرين ديال Security Center")
    assert last_text(env, 557) == "👤 الفريق: صيفط ليا سكرين ديال Security Center"
    tg(111, "/bm_done tg:557")
    assert "رجعتي للمساعد" in last_text(env, 557)
    tg(557, "سؤال جديد")
    assert len(env.claude.calls) == calls + 1
    assert bm_skill.get_case("tg:557")["status"] == "team"


def test_admin_test_mode_does_not_handoff(env):
    tg(111, "/bm")
    env.claude.script = [tool_msg("handoff_to_team", {"summary": "test"}), text_msg("ok")]
    tg(111, "بغيت الفريق")
    res = env.claude.calls[-1]["messages"][-1]["content"][0]["content"]
    assert "وضع التجربة" in res
    assert not bm_skill.in_team("staff:tg:111")


def test_team_reply_reaches_whatsapp_client(env):
    wa = lambda body, phone: app.handle_message(  # noqa: E731
        {"type": "text", "text": {"body": body}, "_phone": phone, "_bsuid": ""})
    wa("/bm MASTER-CODE", "212622222222")
    bm_skill.handoff("wa:212622222222", "test")
    wa("عاوني", "212622222222")
    tg(111, "/bm_reply wa:212622222222 مرحبا، أنا من الفريق")
    assert ("212622222222", "👤 الفريق: مرحبا، أنا من الفريق") in env.wa


def test_unknown_reply_target(env):
    tg(111, "/bm_reply tg:000 hello")
    assert "ما لقيتش" in last_text(env, 111)
