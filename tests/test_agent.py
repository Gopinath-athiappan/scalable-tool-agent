"""Run with: python -m pytest. No keys or network needed."""
import json
import re
import shutil
from datetime import date

import pytest
from langchain_core.messages import AIMessage

from agent import config
from agent.app import Agent
from agent.db import load_prompt
from agent.embeddings import GeminiEmbedder, OfflineEmbedder
from agent.guardrails import build_model, check_inputs, is_no, is_yes, unsupported_values
from agent.load_data import load, read_tools
from agent.llm import for_llm
from agent.offline_llm import OfflineLLM, call
from agent.prompts import dates, get_prompt
from agent.retriever import ToolRetriever, search_again
from agent import limits
from scripts import evaluate


@pytest.fixture
def make_agent(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "RETRY_WAIT", 0)
    return lambda llm=None, paypal=None: Agent(llm or OfflineLLM(), OfflineEmbedder(), paypal)


class ScriptedLLM(OfflineLLM):
    """Returns a fixed list of choices, to test how the graph reacts to a badly behaved LLM."""

    def __init__(self, *choices):
        self.choices = list(choices)

    def choose(self, prompt, messages, tools):
        return self.choices.pop(0) if self.choices else AIMessage("DONE")


def writes(agent):
    return [c for c in agent.paypal.calls if c[0] != "GET"]


# --- Sample requests ---------------------------------------------

def test_invoice_asks_for_email_then_approval_then_creates_and_sends(make_agent):
    agent = make_agent()
    assert agent.send("Send an invoice for $50")["kind"] == "question"
    approval = agent.send("asha@example.com")
    assert approval["kind"] == "approval" and "50.00 USD to asha@example.com" in approval["text"]
    assert writes(agent) == []                       # nothing happens before the yes
    assert agent.send("yes")["kind"] == "reply"
    assert [i["status"] for i in agent.paypal.invoices.values()] == ["SENT"]
    assert len(writes(agent)) == 2                   # one create, one send


def test_sales_total_is_added_up_by_code(make_agent):
    assert "755.74 USD" in make_agent().send("What was my total sales volume last month?")["text"]


def test_disputes_are_filtered_by_customer(make_agent):
    agent = make_agent()
    text = agent.send("Is there a dispute open from user_123?")["text"]
    assert "PP-D-1001" in text and "PP-D-1002" not in text
    assert "no matching" in agent.send("Is there a dispute open from user_999?")["text"]


def test_system_search_lists_tools_and_past_requests(make_agent):
    agent = make_agent()
    assert "create_invoice" in agent.send("What tools are available for managing invoices?")["text"]
    agent.send("Is there a dispute open from user_123?")
    text = agent.send("What's the status of my last request?")["text"]
    assert "user_123" in text and "Success" in text
    assert "no earlier requests" in agent.send("What's the status of my last request?", chat="other")["text"]


def test_articles_answer_how_to_questions(make_agent):
    assert "evidence" in make_agent().send("How do I respond to a dispute?")["text"]


# --- Guardrails --------------------------------------------------------------

def test_no_means_nothing_is_done(make_agent):
    agent = make_agent()
    agent.send("Send an invoice for $50 to asha@example.com")
    agent.send("no")
    assert writes(agent) == []


@pytest.mark.parametrize("answer,expected", [("yes", True), ("Go ahead!", True), ("no", False),
                                             ("yes but make it $60", False), ("", False), ("not ok", False)])
def test_only_a_clear_yes_is_approval(answer, expected):
    assert is_yes(answer) is expected


def test_invented_email_is_treated_as_missing(make_agent):
    agent = make_agent(ScriptedLLM(call("create_invoice", recipient_email="made@up.com", amount=5, currency="USD")))
    assert agent.send("Create an invoice for $5")["kind"] == "question"


def test_tool_that_was_not_retrieved_cannot_run(make_agent):
    agent = make_agent(ScriptedLLM(call("delete_webhook", webhook_id="1")))
    agent.send("Is there a dispute open? 1")
    assert agent.paypal.calls == []


def test_yes_covers_only_the_invoice_it_was_given_for(make_agent):
    agent = make_agent(ScriptedLLM(
        call("create_invoice", recipient_email="a@b.com", amount=5, currency="USD", send_now=True),
        call("send_invoice", invoice_id="INV2-9999")))
    agent.send("Create and send an invoice for $5 to a@b.com, like INV2-9999")
    assert agent.send("yes")["kind"] == "approval"   # a different invoice needs its own yes


def test_input_rules():
    tool = next(t for t in read_tools() if t["name"] == "create_invoice")
    text = "a@b.com $50 -1 0 5000 1.234 fifty dollars"
    good = {"recipient_email": "a@b.com", "amount": 50, "currency": "USD"}
    assert check_inputs(tool, good, text, text)[1:] == ([], [], [])
    for bad in ({"currency": "dollars"}, {"amount": "fifty"}, {"surprise": 1}):       # the LLM may correct these
        assert check_inputs(tool, good | bad, text, text)[2] and not check_inputs(tool, good | bad, text, text)[3], bad
    for bad in ({"amount": -1}, {"amount": 0}, {"amount": 5000}, {"amount": 1.234}):  # it may not touch these
        assert check_inputs(tool, good | bad, text, text)[3], bad
    assert check_inputs(tool, {"amount": 50}, "50", "50")[1] == ["recipient_email", "currency"]


def test_limit_also_covers_nested_amounts():
    tool = next(t for t in read_tools() if t["name"] == "create_batch_payout")
    items = [{"amount": {"value": "600.00", "currency": "USD"}}] * 2
    assert "limit" in check_inputs(tool, {"sender_batch_header": {}, "items": items})[3][0]


def test_date_range_limit():
    tool = next(t for t in read_tools() if t["name"] == "list_transactions")
    assert not check_inputs(tool, {"start_date": "2026-10-01", "end_date": "2026-10-31"})[2]
    assert check_inputs(tool, {"start_date": "2026-01-01", "end_date": "2026-10-31"})[2]
    assert check_inputs(tool, {"start_date": "2026-02-31", "end_date": "2026-03-01"})[2]


def test_llm_can_correct_a_wrong_format(make_agent):
    wrong = dict(recipient_email="a@b.com", amount=5, currency="dollars")
    agent = make_agent(ScriptedLLM(call("create_invoice", **wrong), call("create_invoice", **wrong | {"currency": "USD"})))
    answer = agent.send("Create an invoice for 5 dollars to a@b.com")
    assert answer["kind"] == "approval" and "5.00 USD" in answer["text"]


def test_llm_is_told_whether_it_may_try_again(make_agent):
    def told(**change):
        args = dict(recipient_email="a@b.com", amount=5, currency="USD") | change
        agent = make_agent(ScriptedLLM(call("create_invoice", **args)))
        chat = str(change)
        agent.send(f"Create an invoice for {args['amount']} dollars to a@b.com", chat=chat)
        messages = agent.graph.get_state({"configurable": {"thread_id": chat}}).values["messages"]
        return json.loads([m for m in messages if m.type == "tool"][-1].content)["try_again"]
    assert told(currency="dollars") is True
    assert told(amount=5000) is False


def test_active_prompts_match_the_flow(make_agent):
    conn = make_agent().conn
    assert "try_again" in load_prompt(conn, "choose_tool")
    assert "follow-up question" in load_prompt(conn, "reply")
    for step in ("choose_tool", "ask_user", "reply"):
        assert not re.search(r"\{\w+\}", get_prompt(conn, step)), "a date was not filled in"
        assert "# Role" in get_prompt(conn, step)


def test_code_works_out_the_dates():
    assert dates(date(2027, 1, 5)) == {"today": "2027-01-05", "weekday": "Tuesday", "this_month_start": "2027-01-01",
                                       "last_month_start": "2026-12-01", "last_month_end": "2026-12-31"}


INVOICE = dict(recipient_email="a@b.com", amount=50, currency="USD", send_now=True)


def test_change_at_approval_asks_again_with_the_new_value(make_agent):
    agent = make_agent(ScriptedLLM(call("create_invoice", **INVOICE), call("create_invoice", **INVOICE | {"amount": 60}),
                                   call("send_invoice", invoice_id="INV2-0001")))
    agent.send("Send an invoice for $50 to a@b.com")
    second = agent.send("yes but make it $60")
    assert second["kind"] == "approval" and "60.00 USD" in second["text"] and writes(agent) == []
    agent.send("yes")
    assert len(agent.paypal.invoices) == 1


def test_cancel_when_asked_for_a_detail(make_agent):
    agent = make_agent()
    agent.send("Send an invoice for $50")
    assert agent.send("never mind, cancel it")["kind"] == "reply"
    assert writes(agent) == []
    assert "Cancelled" in agent.send("What's the status of my last request?")["text"]


def test_same_call_twice_runs_once(make_agent):
    agent = make_agent(ScriptedLLM(call("create_invoice", **INVOICE), call("create_invoice", **INVOICE)))
    agent.send("Create an invoice for $50 to a@b.com")
    assert agent.send("yes")["kind"] == "reply"
    assert len(agent.paypal.invoices) == 1


@pytest.mark.parametrize("request_text,made_up", [
    ("Invoice a@b.com for 50", "currency"),            # no currency given
    ("Invoice a@b.com in dollars", "amount"),          # no amount given
    ("Send an invoice for $50", "recipient_email")])   # no email given
def test_every_invented_invoice_detail_is_asked_for(request_text, made_up):
    tool = next(t for t in read_tools() if t["name"] == "create_invoice")
    assert check_inputs(tool, INVOICE, request_text, request_text)[1] == [made_up]


@pytest.mark.parametrize("answer,expected", [("no", True), ("Never mind.", True), ("cancel it", True), ("don’t", True),
                                             ("no, send it to b@c.com", False), ("yes", False), ("make it $60", False)])
def test_plain_no(answer, expected):
    assert is_no(answer) is expected


class LyingLLM(ScriptedLLM):
    """Writes replies with details that are not in the facts."""

    def __init__(self, *drafts):
        super().__init__(call("list_disputes"))
        self.drafts, self.seen = list(drafts), []

    def write(self, prompt, facts, kind):
        self.seen.append(facts)
        return self.drafts.pop(0)


def test_invented_values_in_a_reply_are_corrected(make_agent):
    llm = LyingLLM("Dispute PP-D-9999 is open for $88.", "Dispute PP-D-1001 is open.")
    assert make_agent(llm).send("Any dispute open?")["text"] == "Dispute PP-D-1001 is open."
    assert "PP-D-9999" in json.loads(llm.seen[1])["correction"]


def test_reply_falls_back_to_plain_facts(make_agent):
    llm = LyingLLM("I emailed boss@evil.com.", "I refunded $88.")
    text = make_agent(llm).send("Any dispute open?")["text"]
    assert text == "Here is what I can confirm. list disputes: done."


def test_true_values_in_a_reply_are_accepted():
    facts = json.dumps({"total": "1755.70", "id": "INV2-0001", "to": "a@b.com", "from": "2026-11-01"})
    assert unsupported_values("From 1 November 2026 you sold $1,755.70 to A@b.com on INV2-0001, in 5 sales.", facts) == []
    assert unsupported_values("INV2-0002, $17, 1755.71, c@d.com", facts) == ["c@d.com", "INV2-0002", "$17", "1755.71"]


def test_reply_gets_the_real_changes_from_code(make_agent):
    llm = LyingLLM("ok", "ok")
    llm.choices = [call("create_invoice", **INVOICE)]
    agent = make_agent(llm)
    agent.send("Create an invoice for $50 to a@b.com")
    agent.send("no")
    facts = json.loads(llm.seen[-1])
    assert facts["actions_completed"] == [] and "did not approve" in facts["actions_not_completed"][0]["reason"]


def test_empty_llm_answer_is_asked_again(make_agent):
    agent = make_agent(ScriptedLLM(AIMessage(""), call("list_disputes")))
    assert "PP-D-1001" in agent.send("Any dispute open?")["text"]


def test_agent_stops_if_the_llm_loops(make_agent):
    agent = make_agent(ScriptedLLM(*[call("system_search", about="tools", query="x") for _ in range(50)]))
    assert "too many steps" in agent.send("loop")["text"]


def test_search_again_keeps_the_earlier_tools(make_agent):
    agent = make_agent(ScriptedLLM(
        call("search_tools", query="list transactions"),
        call("create_invoice", amount=50, currency="USD", send_now=True)))
    assert agent.send("Send an invoice for $50")["kind"] == "question"


def test_llm_may_call_a_tool_before_the_user_gave_everything():
    tool = next(t for t in read_tools() if t["name"] == "create_invoice")
    assert for_llm(tool)["function"]["parameters"]["required"] == []
    assert check_inputs(tool, {"amount": 50, "currency": "USD"}, "$50", "$50")[1] == ["recipient_email"]


def test_changed_prompts_are_loaded_on_the_next_start(make_agent, monkeypatch, tmp_path):
    shutil.copytree(config.DATA, tmp_path / "data", ignore=shutil.ignore_patterns("*.db*"))
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    make_agent()
    (tmp_path / "data" / "prompts" / "ask_user.v99.md").write_text("A newer prompt")
    assert load_prompt(make_agent().conn, "ask_user") == "A newer prompt"


def test_searching_again_leads_to_the_tool_it_already_had(make_agent):
    """Seen live: the LLM searched for 'capture authorized payment' while holding that very tool."""
    agent = make_agent()
    pick = evaluate.ask_llm(ScriptedLLM(call("search_tools", query="capture authorized payment"), call("capture_authorized_payment")),
                            agent.retriever, [agent.retriever.by_name["capture_authorized_payment"]], "Collect the held money")
    assert pick["tool"] == "capture_authorized_payment" and pick["searches"] == 1
    names, message = search_again(agent.retriever, "capture authorized payment", ["capture_authorized_payment", "list_products"])
    assert message["best_matches"][0] == "capture_authorized_payment" and "list_products" in names


def test_no_service_tool_forces_the_llm_to_invent_inputs():
    from agent.tools import BUILT_IN
    assert all(for_llm(t)["function"]["parameters"]["required"] == [] for t in read_tools(500))
    assert for_llm(BUILT_IN["search_tools"])["function"]["parameters"]["required"] == ["query"]


def test_questions_name_real_tools_and_inputs():
    tools = {t["name"]: t for t in read_tools(50)}
    texts = [q["question"] for qs in evaluate.SETS.values() for q in qs]
    assert len(texts) == len(set(texts)) == 50
    for q in (q for qs in evaluate.SETS.values() for q in qs):
        assert set(q["tools"]) <= set(tools), q
        assert set(q.get("inputs", {})) <= set(tools[q["tools"][0]]["input_schema"]["properties"]), q


def test_search_again_has_a_limit(make_agent):
    agent = make_agent(ScriptedLLM(*[call("search_tools", query="x") for _ in range(4)]))
    assert "Search limit" in agent.send("something odd")["text"]


# --- Failures and saved state ------------------------------------------------

@pytest.mark.parametrize("timeouts", [["before"], ["after"], [None, "before"], [None, "after"]])
def test_timeout_never_creates_or_sends_twice(make_agent, timeouts):
    agent = make_agent()
    agent.send("Send an invoice for $50 to asha@example.com")
    agent.paypal.timeouts = timeouts
    assert "was sent" in agent.send("yes")["text"]
    assert len(agent.paypal.invoices) == 1


def test_gives_up_after_three_timeouts_and_says_so(make_agent):
    agent = make_agent()
    agent.send("Send an invoice for $50 to asha@example.com")
    agent.paypal.timeouts = ["before"] * 3
    assert "unknown" in agent.send("yes")["text"]
    assert "Failed" in agent.send("What's the status of my last request?")["text"]


def test_waiting_question_survives_a_restart(make_agent):
    make_agent().send("Send an invoice for $50")
    assert make_agent().send("asha@example.com")["kind"] == "approval"   # a new Agent, same database


def test_chat_recovers_after_the_llm_crashes(make_agent):
    class Broken(OfflineLLM):
        def write(self, *a):
            raise ConnectionError("LLM is down")
    agent = make_agent(Broken())
    with pytest.raises(ConnectionError):
        agent.send("Send an invoice for $50")
    agent = make_agent()
    assert "Failed" in agent.send("What's the status of my last request?")["text"]
    messages = agent.graph.get_state({"configurable": {"thread_id": "main"}}).values["messages"]
    asked = {c["id"] for m in messages if isinstance(m, AIMessage) for c in m.tool_calls}
    assert asked == {m.tool_call_id for m in messages if m.type == "tool"}


# --- 500 tools and Gemini format ---------------------------------------------

def test_500_tools_load_and_every_schema_is_valid(make_agent):
    agent = make_agent()
    assert load(agent.conn, agent.embedder, 500) == 500
    retriever = ToolRetriever(agent.conn, agent.embedder)
    assert retriever.search("create invoice in accounting")[0]["name"] == "accounting_create_invoice"
    for tool in retriever.tools:
        build_model(tool["input_schema"])


TOO_FAST = "429 RESOURCE_EXHAUSTED EmbedContentRequestsPerMinute Please retry in 28.2s."


class LimitedGemini:
    """Imitates the free tier: at most 100 texts a minute."""

    def __init__(self):
        self.models, self.this_minute, self.total = self, 0, 0

    def embed_content(self, model, contents, config):
        if self.this_minute + len(contents) > 100:
            raise RuntimeError(TOO_FAST)
        self.this_minute += len(contents)
        self.total += len(contents)
        vector = type("V", (), {"values": [1.0] * config.output_dimensionality})
        return type("R", (), {"embeddings": [vector] * len(contents)})


def test_embedding_waits_for_the_free_limit_and_saves_results(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CACHE_PATH", tmp_path / "cache.db")
    monkeypatch.setattr(config, "GEMINI_API_KEY", "test")
    embedder, gemini, waits = GeminiEmbedder(), LimitedGemini(), []
    embedder.client = gemini
    monkeypatch.setattr(limits.time, "sleep", lambda s: (waits.append(s), setattr(gemini, "this_minute", 0)))
    items = [("tool", str(n)) for n in range(230)]
    assert embedder.documents(items).shape == (230, config.DIMENSIONS)
    assert len(waits) == 2 and waits[0] > 28
    embedder.documents(items)
    assert gemini.total == 230                       # the second time nothing is sent


def test_daily_limit_stops_at_once(monkeypatch):
    monkeypatch.setattr(limits.time, "sleep", lambda s: pytest.fail("should not wait"))

    def used_up():
        raise RuntimeError("429 RESOURCE_EXHAUSTED GenerateRequestsPerDayPerProjectPerModel-FreeTier. Please retry in 5s")
    with pytest.raises(limits.DailyLimit):
        limits.with_wait(used_up)


def test_busy_model_is_tried_again(monkeypatch):
    waits, answers = [], [RuntimeError("503 UNAVAILABLE. high demand")] * 2 + ["fine"]
    monkeypatch.setattr(limits.time, "sleep", waits.append)

    def ask():
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    assert limits.with_wait(ask) == "fine" and waits == [2, 4]


def test_other_errors_are_not_retried():
    calls = []
    with pytest.raises(ValueError):
        limits.with_wait(lambda: calls.append(1) or int("x"))
    assert len(calls) == 1


def test_input_scoring():
    q = {"inputs": {"amount": 50, "currency": "USD"}}
    want = evaluate.expected_inputs(q)
    assert evaluate.inputs_right(want, {"amount": "50.00", "currency": "usd", "note": "extra is fine"})
    assert not evaluate.inputs_right(want, {"amount": 5, "currency": "USD"})
    assert not evaluate.inputs_right(want, {"amount": 50})
    dates = evaluate.expected_inputs({"inputs": {"start_date": "{last_month_start}"}})
    assert dates["start_date"].endswith("-01")


def test_evaluation_scores_tool_and_inputs(make_agent):
    scores = evaluate.test_llm(make_agent().retriever, OfflineLLM(), evaluate.SETS["tuning"])["all tools"]
    assert scores["errors"] == 0 and scores["right_tool"] >= 3 and scores["right_inputs"] >= 3


def test_gemini_accepts_the_tool_format():
    """Builds the request without sending it."""
    from langchain_google_genai import ChatGoogleGenerativeAI
    from agent.tools import BUILT_IN
    tools = [for_llm(t) for t in [*read_tools(500), *BUILT_IN.values()]]
    model = ChatGoogleGenerativeAI(model="gemini-test", google_api_key="dummy").bind_tools(tools)
    assert "create_invoice" in json.dumps(model.kwargs, default=str)
