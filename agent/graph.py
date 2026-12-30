"""The agent as a LangGraph flowchart.

    find_tools -> choose_tool -> check_inputs -> get_approval -> run_tool -> back to choose_tool
                      |               |
                    reply         ask_user -> wait_for_user -> back to choose_tool

Each function below is one box. It reads the shared state and returns only what changed.
LangGraph saves the state after every box, so the agent can stop, wait for the user and carry on.
"""
import json
from datetime import date
from typing import Annotated, TypedDict

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import interrupt

from . import config, db, guardrails
from .prompts import get_prompt
from .tools import BUILT_IN


class State(TypedDict, total=False):
    messages: Annotated[list, add_messages]  # the chat; add_messages appends instead of replacing
    request: str             # what the user asked for
    chat: str                # which chat this is
    log_id: int              # row in request_log
    active_tools: list[str]  # service tools the LLM may see and use now
    call: dict | None        # the tool call being worked on: name, args, id
    missing: list[str]       # inputs the user still has to give
    question: str            # what we are asking the user
    next: str                # which box the last check chose
    steps: int
    searches: int
    results: list[dict]      # tool results for this request
    pre_approved: list[dict] # follow-up calls covered by an earlier yes


def build_graph(conn, llm, retriever, runner, checkpointer):

    def answer_call(call: dict, result: dict) -> ToolMessage:
        """Every tool call must get a result message, even if we refused to run it."""
        return ToolMessage(json.dumps(result), name=call["name"], tool_call_id=call["id"])

    def lookup(name: str) -> dict | None:
        return BUILT_IN.get(name) or retriever.by_name.get(name)

    def write_checked(step: str, facts: dict, plain: str) -> str:
        """Guardrail for text the user sees: every email, ID and amount in it must be in the facts.

        The LLM gets one chance to correct itself. After that, code writes a plain message instead.
        """
        prompt, known = get_prompt(conn, step), json.dumps(facts, ensure_ascii=False)
        text = llm.write(prompt, known, step)
        wrong = guardrails.unsupported_values(text, known)
        if wrong or not text.strip():
            note = f"Your draft had values that are not in the facts: {', '.join(wrong)}. Write it again without them."
            text = llm.write(prompt, json.dumps({**facts, "correction": note}, ensure_ascii=False), step)
            wrong = guardrails.unsupported_values(text, known)
        return plain if wrong or not text.strip() else text.strip()

    def find_tools(state: State):
        """RAG: search the API store. Runs before the LLM, and again whenever the LLM calls search_tools."""
        call = state.get("call")
        if not call:
            found = [t["name"] for t in retriever.search(state["request"], config.TOP_K)]
            # Keep earlier tools too: a short follow-up such as "the second one" finds nothing useful by itself.
            earlier = [n for n in state.get("active_tools", []) if n not in found]
            return {"active_tools": found + earlier[:config.TOP_K]}
        if state["searches"] >= config.MAX_SEARCHES:
            result = {"ok": False, "error": "Search limit reached. No suitable tool was found."}
            return {"call": None, "messages": [answer_call(call, result)], "results": state["results"] + [
                {"tool": "search_tools", "result": result}]}
        found = [t["name"] for t in retriever.search(str(call["args"].get("query", "")), config.WIDER_K)]
        # Add to the earlier tools, do not replace them: a later step may still need one.
        earlier = [n for n in state["active_tools"] if n not in found]
        return {"active_tools": found + earlier[:config.WIDER_K], "searches": state["searches"] + 1, "call": None,
                "messages": [answer_call(call, {"ok": True, "found": found})]}

    def choose_tool(state: State):
        """LLM: pick the next tool and fill in its inputs, or decide the request is finished."""
        if state["steps"] >= config.MAX_STEPS:
            return {"call": None, "results": state["results"] + [
                {"tool": "", "result": {"ok": False, "error": "Stopped: this request needed too many steps"}}]}
        prompt = get_prompt(conn, "choose_tool")
        tools = [lookup(n) for n in state["active_tools"] if lookup(n)] + list(BUILT_IN.values())
        message = llm.choose(prompt, state["messages"], tools)
        if not message.tool_calls and not message.text.strip():
            message = llm.choose(prompt, state["messages"], tools)   # an empty answer is a glitch: ask once more
        if not message.tool_calls:
            return {"call": None, "steps": state["steps"] + 1}
        first, *others = message.tool_calls
        # One call at a time keeps the order safe: create first, then send.
        skipped = [answer_call(c, {"ok": False, "try_again": True, "error": "Not run. Call one tool at a time."}) for c in others]
        return {"messages": [message, *skipped], "steps": state["steps"] + 1,
                "call": {"name": first["name"], "args": first["args"], "id": first["id"]}}

    def check_inputs(state: State):
        """Guardrail, fixed rules only: is the tool allowed, and are its inputs complete and valid?"""
        call, name = state["call"], state["call"]["name"]
        tool = lookup(name)
        if tool is None or (name not in BUILT_IN and name not in state["active_tools"]):
            result = {"ok": False, "try_again": True, "error": f"{name} is not one of your current tools"}
            return {"next": "choose_tool", "call": None, "messages": [answer_call(call, result)]}
        typed = " ".join(m.content for m in state["messages"] if isinstance(m, HumanMessage))
        seen = typed + " ".join(m.content for m in state["messages"] if isinstance(m, ToolMessage))
        args, missing, mistakes, blocked = guardrails.check_inputs(tool, call["args"], typed, seen)
        if mistakes or blocked:
            # A wrong format goes back to the LLM to correct. A broken money rule ends the attempt.
            result = {"ok": False, "try_again": not blocked, "error": "; ".join(blocked or mistakes)}
            return {"next": "choose_tool", "call": None, "messages": [answer_call(call, result)],
                    "results": state["results"] + [{"tool": name, "inputs": call["args"], "result": result}]}
        if missing:
            return {"next": "ask_user", "missing": missing}
        call = {**call, "args": args}
        # The same call twice in one request is never useful, and could create or send something twice.
        for r in state["results"]:
            if r["tool"] == name and r.get("inputs") == args and not r["result"].get("try_again"):
                note = "Already done. Use this result" if r["result"]["ok"] else "Already tried, and it did not work"
                return {"next": "choose_tool", "call": None, "messages": [answer_call(call, {**r["result"], "note": note})]}
        covered = {"name": name, "args": args} in state["pre_approved"]
        return {"call": call, "next": "get_approval" if tool["needs_approval"] and not covered else "run_tool"}

    def ask_user(state: State):
        """LLM: word a question about the missing inputs."""
        call = state["call"]
        rules = lookup(call["name"])["input_schema"]["properties"]
        facts = {"request": state["request"], "missing": state["missing"],
                 "meaning": {m: rules[m].get("description", "") for m in state["missing"]},
                 "known": {k: v for k, v in call["args"].items() if k not in state["missing"]}}
        plain = "I need one more thing: " + ", ".join(m.replace("_", " ") for m in state["missing"]) + "?"
        return {"question": write_checked("ask_user", facts, plain)}

    def wait_for_user(state: State):
        """Pause. LangGraph re-runs this box from its first line on resume, so the LLM call lives in ask_user."""
        answer = interrupt({"kind": "question", "text": state["question"]})
        if guardrails.is_no(answer):
            result = {"ok": False, "error": "The user cancelled, so nothing was done"}
            return {"next": "reply", "call": None, "missing": [], "messages": [answer_call(state["call"], result), HumanMessage(answer)],
                    "results": state["results"] + [{"tool": state["call"]["name"], "result": result}]}
        result = {"ok": False, "try_again": True, "error": f"Not run: missing {', '.join(state['missing'])}. The user's answer follows."}
        return {"next": "choose_tool", "call": None, "missing": [],
                "messages": [answer_call(state["call"], result), HumanMessage(answer)]}

    def get_approval(state: State):
        """Guardrail: a person must say yes before anything is created, sent, changed or deleted."""
        call = state["call"]
        answer = interrupt({"kind": "approval", "text": approval_text(call)})
        if guardrails.is_yes(answer):
            return {"next": "run_tool"}
        if not guardrails.is_no(answer):   # such as "make it $60": the LLM changes the call, then approval is asked again
            result = {"ok": False, "try_again": True, "error": "Not run, because the user did not say yes. Their answer follows."}
            return {"next": "choose_tool", "call": None, "messages": [answer_call(call, result), HumanMessage(answer)]}
        result = {"ok": False, "error": "The user did not approve this, so nothing was done"}
        return {"next": "choose_tool", "call": None, "messages": [answer_call(call, result), HumanMessage(answer)],
                "results": state["results"] + [{"tool": call["name"], "inputs": call["args"], "result": result}]}

    def run_tool(state: State):
        """Code: call the API, then hand the result back to the LLM."""
        call = state["call"]
        result = runner.run(lookup(call["name"]), call["args"], state["chat"], state["log_id"])
        update = {"call": None, "messages": [answer_call(call, result)],
                  "results": state["results"] + [{"tool": call["name"], "inputs": call["args"], "result": result}]}
        if call["name"] == "create_invoice" and call["args"].get("send_now") and result["ok"]:
            # The user approved "create and send", so sending exactly this invoice needs no second question.
            update["pre_approved"] = state["pre_approved"] + [{"name": "send_invoice", "args": {"invoice_id": result["id"]}}]
        return update

    def reply(state: State):
        """LLM: tell the user what happened, using only the tool results."""
        # Code, not the LLM, lists what really changed.
        changes = [r for r in state["results"] if (lookup(r["tool"]) or {}).get("needs_approval")]
        done = [r["tool"] for r in changes if r["result"]["ok"]]
        failed = [{"action": r["tool"], "reason": r["result"]["error"]} for r in changes if not r["result"]["ok"]]
        facts = {"request": state["request"], "conversation": recent_chat(state["messages"]), "results": state["results"],
                 "actions_completed": done, "actions_not_completed": failed,
                 "you_can_help_with": list(dict.fromkeys(t["category"] for t in retriever.tools))[:8],
                 "today": date.today().isoformat()}
        text = write_checked("reply", facts, plain_summary(state["results"]))
        last = state["results"][-1] if state["results"] else None
        if last is None:
            status = "No tool used"
        elif last["result"]["ok"]:
            status = "Success"
        else:
            error = last["result"]["error"]
            status = "Not approved" if "did not approve" in error else "Cancelled" if "cancelled" in error else "Failed"
        db.log_update(conn, state["log_id"], status=status, tool=last["tool"] if last else "",
                      detail="" if last is None else last["result"].get("error", ""))
        return {"messages": [AIMessage(text)]}

    def after_choice(state: State):
        if not state["call"]:
            return "reply"
        return "find_tools" if state["call"]["name"] == "search_tools" else "check_inputs"

    graph = StateGraph(State)
    for box in (find_tools, choose_tool, check_inputs, ask_user, wait_for_user, get_approval, run_tool, reply):
        graph.add_node(box.__name__, box)
    graph.add_edge(START, "find_tools")
    graph.add_edge("find_tools", "choose_tool")
    graph.add_conditional_edges("choose_tool", after_choice, ["find_tools", "check_inputs", "reply"])
    graph.add_conditional_edges("check_inputs", lambda s: s["next"], ["choose_tool", "ask_user", "get_approval", "run_tool"])
    graph.add_edge("ask_user", "wait_for_user")
    graph.add_conditional_edges("wait_for_user", lambda s: s["next"], ["choose_tool", "reply"])
    graph.add_conditional_edges("get_approval", lambda s: s["next"], ["run_tool", "choose_tool"])
    graph.add_edge("run_tool", "choose_tool")
    graph.add_edge("reply", END)
    return graph.compile(checkpointer=checkpointer)


def recent_chat(messages: list, count: int = 10) -> list[dict]:
    """What the user and the agent said, without tool calls and their results."""
    said = [{"from": "user" if isinstance(m, HumanMessage) else "agent", "text": m.text} for m in messages
            if isinstance(m, HumanMessage) or (isinstance(m, AIMessage) and not m.tool_calls)]
    return said[-count:]


def plain_summary(results: list[dict]) -> str:
    """Used only if the LLM's reply fails its check twice."""
    if not results:
        return "I'm not sure what you need. Could you say it another way?"
    parts = [f'{r["tool"].replace("_", " ") or "request"}: ' + ("done" if r["result"]["ok"] else r["result"].get("error", "failed"))
             for r in results]
    return "Here is what I can confirm. " + "; ".join(parts) + "."


def approval_text(call: dict) -> str:
    """Built by code, so the user always sees the exact values that will be used."""
    a = call["args"]
    if call["name"] == "create_invoice":
        action = "Create and send" if a.get("send_now") else "Create a draft of"
        note = f' with the note "{a["note"]}"' if a.get("note") else ""
        return f'{action} an invoice for {a["amount"]:.2f} {a["currency"]} to {a["recipient_email"]}{note}?'
    return f'Run {call["name"].replace("_", " ")} with {json.dumps(a, ensure_ascii=False)}?'
