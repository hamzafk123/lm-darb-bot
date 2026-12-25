"""التجربة ديال البوت (demo.py)."""
import pytest

import app
import bm_skill
import demo
import shop
from test_bm_skill import P, W, env, last_text, say, team_texts, text_msg, tool_msg  # noqa: F401

ORDER = {"items": [{"id": "bag", "qty": 1}, {"id": "honey", "qty": 2}], "name": "Sara", "city": "Rabat"}


def test_new_number_not_answered_by_ai_until_demo(env):
    say(601, "salam")
    assert "تجربة" in last_text(env, 601) and env.claude.calls == []
    say(601, "wach kayn chi haja")
    assert env.claude.calls == [] and any("wach kayn" in t for t in team_texts(env))


def test_demo_chat_not_forwarded_and_admin_told_once(env):
    say(601, "demo_start")
    n = len(team_texts(env))
    assert n == 1 and "تجربة" in team_texts(env)[0]
    env.claude.script = [text_msg("120 درهم")]
    say(601, "بشحال العسل")
    assert last_text(env, 601) == "120 درهم" and len(team_texts(env)) == n
    say(601, "demo_start")
    assert len(team_texts(env)) == n


def test_order_total_is_computed_and_confirm(env):
    say(601, "demo")
    env.claude.script = [tool_msg("create_order", ORDER)]
    say(601, "I want a leather bag and 2 honey, Sara, Rabat")
    assert "590 MAD" in last_text(env, 601) and "free" in last_text(env, 601)
    say(601, "demo_confirm")
    assert "DEMO-" in last_text(env, 601) and "confirmed" in last_text(env, 601)
    say(601, "demo_confirm")
    assert "ended" in last_text(env, 601)
    assert not shop._kv("orders_open", [])
    env.claude.script = [text_msg("ok")]
    say(601, "thanks")
    roles = [m["role"] for m in env.claude.calls[-1]["messages"]]
    assert roles == ["user", "assistant"] * (len(roles) // 2) + ["user"]


def test_small_order_pays_delivery(env):
    say(601, "essai")
    env.claude.script = [tool_msg("create_order", {"items": [{"id": "argan", "qty": 1}], "name": "Ali", "city": "Fes"})]
    say(601, "je veux huile argan")
    assert "120 MAD" in last_text(env, 601) and "Livraison: 30" in last_text(env, 601)


def test_lead_and_exit_go_back_to_team(env):
    say(601, "demo")
    say(601, "demo_lead")
    assert any("🔥" in t and W(601) in t for t in team_texts(env))
    say(601, "I sell shoes")
    assert any("I sell shoes" in t for t in team_texts(env)) and env.claude.calls == []
    say(602, "تجربة"); say(602, "خروج"); say(602, "سؤال حقيقي")
    assert any("سؤال حقيقي" in t for t in team_texts(env)) and env.claude.calls == []


def test_contact_team_tool(env):
    say(601, "demo")
    env.claude.script = [tool_msg("contact_team", {"reason": "wants price"})]
    say(601, "how much is this bot")
    assert any("wants price" in t for t in team_texts(env)) and demo._state(W(601)) is None


def test_real_order_and_receipt_work_during_demo(env):
    say(601, "demo")
    say(601, "طلب جديد RB-ABCD12\nالمنتجات: x (#1)\nالإجمالي: 149")
    assert "RB-ABCD12" in last_text(env, 601)
    say(601, photo=True)
    assert any("لقطة الدفع" in t for t in team_texts(env)) and env.claude.calls == []


def test_limits_error_and_idle(env, monkeypatch):
    monkeypatch.setattr(demo, "DEMO_USER_LIMIT", 1)
    say(601, "demo")
    env.claude.script = [RuntimeError("x")]
    say(601, "hello")
    assert "technical problem" in last_text(env, 601)
    say(601, "hello")
    assert "daily limit" in last_text(env, 601) and len(env.claude.calls) == 1
    s = bm_skill._kv(f"demo:{W(601)}"); s["at"] -= 3 * 3600
    say(601, "real question")
    assert any("real question" in t for t in team_texts(env))


def test_admin_can_try_and_commands_still_work(env):
    say(111, "/demo")
    env.claude.script = [text_msg("مرحبا")]
    say(111, "salam")
    assert last_text(env, 111) == "مرحبا"
    say(111, "/orders")
    assert "طلب" in last_text(env, 111) and len(env.claude.calls) == 1
    say(111, "stop")
    say(111, "salam")
    assert len(env.claude.calls) == 1


def test_paid_client_is_untouched(env):
    say(557, "/bm MASTER-CODE")
    env.claude.script = [text_msg("bm")]
    say(557, "demo")
    assert last_text(env, 557) == "bm" and env.claude.calls[-1]["tools"] == bm_skill.TOOLS


def test_buttons_fit_whatsapp_limits():
    labels = [v[1] for v in demo.INTRO.values()] + [t[k] for t in demo.T.values() for k in ("ok", "no", "lead", "exit")]
    assert all(len(x) <= 20 for x in labels)
    assert all(len(v[0]) < 1000 for v in demo.INTRO.values()) and set(demo.T["ar"]) == set(demo.T["fr"]) == set(demo.T["en"])


def test_slash_demo_works_for_everyone_even_after_recent_ack(env):
    say(601, "salam")
    say(601, "/demo")
    assert "Atlas Shop" in last_text(env, 601) and "بدأت التجربة" in last_text(env, 601)
    env.claude.script = [text_msg("350 درهم")]
    say(601, "أريد حقيبة جلدية")
    assert last_text(env, 601) == "350 درهم"
