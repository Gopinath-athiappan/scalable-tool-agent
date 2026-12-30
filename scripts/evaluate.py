"""Does the design hold up as tools grow from 50 to 500?

    python -m scripts.evaluate              # search only, works without keys
    python -m scripts.evaluate --llm        # also: right tool and inputs chosen? (needs a Gemini key)
    python -m scripts.evaluate --langsmith  # also: record it in LangSmith (add --llm to record all three scores)
"""
import argparse
import hashlib
import json
import os
import tempfile
from datetime import date, timedelta
from pathlib import Path

os.environ["AGENT_DB"] = str(Path(tempfile.mkdtemp()) / "evaluate.db")   # never touch the real database

from agent import config, db                              # noqa: E402
from agent.embeddings import make_embedder                # noqa: E402
from agent.limits import Cache, DailyLimit                # noqa: E402
from agent.load_data import load                          # noqa: E402
from agent.prompts import get_prompt                      # noqa: E402
from agent.retriever import ToolRetriever, search_again    # noqa: E402
from agent.tools import BUILT_IN                          # noqa: E402

SIZES = (50, 114, 500)
LLM_SIZE = 500
MAX_CHOICES = 3               # LLM decisions per question: it may search again before it picks a tool
# The prompts and tool descriptions were improved with the first set, so only the fresh set is a fair score.
SETS = {"tuning": json.loads((config.DATA / "test_questions.json").read_text()),
        "fresh": json.loads((config.DATA / "test_questions_fresh.json").read_text())}


def right_tool_found(tools: list[dict], question: dict) -> bool:
    return any(t["name"] in question["tools"] for t in tools)


def expected_inputs(question: dict) -> dict:
    """Fill in the dates, so 'last month' is right whenever this runs."""
    end = date.today().replace(day=1) - timedelta(days=1)
    dates = {"{last_month_start}": end.replace(day=1).isoformat(), "{last_month_end}": end.isoformat()}
    return {k: dates.get(v, v) for k, v in question.get("inputs", {}).items()}


def inputs_right(expected: dict, given: dict) -> bool:
    """Every expected value must be there. Extra optional inputs are allowed."""
    def same(want, got) -> bool:
        if isinstance(want, (int, float)):
            try:
                return float(got) == want
            except (TypeError, ValueError):
                return False
        return str(got).strip().lower() == str(want).lower()
    return all(k in given and same(v, given[k]) for k, v in expected.items())


def test_search(retriever, questions: list[dict]) -> dict:
    out = {}
    for mode in ("vector", "hybrid"):
        for k in (config.TOP_K, config.WIDER_K):
            out[mode, k] = [q["question"] for q in questions
                            if not right_tool_found(retriever.search(q["question"], k, mode=mode), q)]
    return out


def pick_tool(llm, retriever, tools: list[dict], question: str) -> dict:
    """Let the LLM decide as in the real chat, until it picks a tool other than search_tools. Nothing is run.

    Gemini's answers are saved, so a run stopped by the daily limit can continue later.
    """
    if llm.name != "gemini":
        return ask_llm(llm, retriever, tools, question)
    # A changed tool or prompt gives a new key, so old answers are never mixed with new ones.
    setup = json.dumps([tools, db.load_prompt(db.connect(), "choose_tool"), MAX_CHOICES], sort_keys=True)
    cache, key = Cache("picks"), f"{config.GEMINI_MODEL}|{date.today():%Y-%m}|{hashlib.sha256(setup.encode()).hexdigest()}|{question}"
    saved = cache.get(key)
    if saved is None:
        saved = json.dumps(ask_llm(llm, retriever, tools, question))
        cache.put(key, saved)
    return json.loads(saved)


def ask_llm(llm, retriever, tools: list[dict], question: str) -> dict:
    from langchain_core.messages import HumanMessage, ToolMessage
    prompt = get_prompt(db.connect(), "choose_tool")
    messages = [HumanMessage(question, additional_kwargs={"new_request": True})]
    names, tokens = [t["name"] for t in tools], 0
    for searches in range(MAX_CHOICES):
        answer = llm.choose(prompt, messages, [*(retriever.by_name[n] for n in names), *BUILT_IN.values()])
        tokens += (answer.usage_metadata or {}).get("input_tokens", 0)
        if not answer.tool_calls:
            return {"tool": "", "inputs": {}, "searches": searches, "tokens": tokens}
        first, *others = answer.tool_calls
        if first["name"] != "search_tools":
            return {"tool": first["name"], "inputs": first["args"], "searches": searches, "tokens": tokens}
        found, note = search_again(retriever, str(first["args"].get("query", "")), names)
        if len(names) < len(retriever.tools):        # "all tools" already shows everything
            names = found
        messages += [answer, ToolMessage(json.dumps(note), name=first["name"], tool_call_id=first["id"]),
                     *(ToolMessage('{"ok": false, "try_again": true}', name=c["name"], tool_call_id=c["id"]) for c in others)]
    return {"tool": "search_tools", "inputs": {}, "searches": MAX_CHOICES, "tokens": tokens}


def test_llm(retriever, llm, questions: list[dict]) -> dict:
    """Top 5 only, compared with showing the LLM every tool."""
    out = {}
    for label, pick in (("top 5", retriever.search), ("all tools", lambda text: retriever.tools)):
        score = {"right_tool": 0, "at_once": 0, "right_inputs": 0, "errors": 0, "tokens": 0, "wrong": []}
        for q in questions:
            try:
                choice = pick_tool(llm, retriever, pick(q["question"]), q["question"])
            except DailyLimit:
                raise
            except Exception as error:
                score["errors"] += 1
                print(f"  {label}: {type(error).__name__}: {str(error)[:120]}")
                continue
            right = choice["tool"] in q["tools"]
            score["right_tool"] += right
            score["at_once"] += right and choice["searches"] == 0
            score["right_inputs"] += bool(q.get("inputs")) and right and inputs_right(expected_inputs(q), choice["inputs"])
            score["tokens"] += choice["tokens"]
            if not right or not inputs_right(expected_inputs(q), choice["inputs"]):
                score["wrong"].append(f'{q["question"]} -> {choice["tool"] or "no tool"} {json.dumps(choice["inputs"], ensure_ascii=False)[:150]}')
        out[label] = {**score, "tokens": score["tokens"] // len(questions)}
    return out


def langsmith_parts(retriever, llm=None):
    """What to run for each question, and how to score it."""
    def answer(inputs: dict) -> dict:
        tools = retriever.search(inputs["question"])
        out = {"found": [t["name"] for t in tools]}
        return out | pick_tool(llm, retriever, tools, inputs["question"]) if llm else out

    def right_tool_in_top_5(outputs: dict, reference_outputs: dict) -> bool:
        return any(t in reference_outputs["tools"] for t in outputs["found"])

    def right_tool_chosen(outputs: dict, reference_outputs: dict) -> bool:
        return outputs["tool"] in reference_outputs["tools"]

    def right_inputs(outputs: dict, reference_outputs: dict) -> dict:
        if not reference_outputs.get("inputs"):
            return {"key": "right_inputs", "score": None, "comment": "This question has no fixed inputs"}
        return {"key": "right_inputs", "score": right_tool_chosen(outputs, reference_outputs) and
                inputs_right(expected_inputs(reference_outputs), outputs["inputs"])}

    return answer, [right_tool_in_top_5] + ([right_tool_chosen, right_inputs] if llm else [])


def record_in_langsmith(retriever, set_name: str, llm=None) -> None:
    from langsmith import Client
    client, name = Client(), f"tool-questions-{set_name}"
    if not client.has_dataset(dataset_name=name):
        dataset = client.create_dataset(name)
        client.create_examples(dataset_id=dataset.id, examples=[
            {"inputs": {"question": q["question"]}, "outputs": {"tools": q["tools"], "inputs": q.get("inputs", {})}}
            for q in SETS[set_name]])
    answer, scorers = langsmith_parts(retriever, llm)
    client.evaluate(answer, data=name, evaluators=scorers, experiment_prefix=f"{set_name}-{len(retriever.tools)}-tools")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--llm", action="store_true")
    parser.add_argument("--langsmith", action="store_true")
    args = parser.parse_args()
    if args.llm and not config.GEMINI_API_KEY:
        parser.error("--llm needs a real GEMINI_API_KEY in .env")
    if args.langsmith and not config.LANGSMITH_ON:
        parser.error("--langsmith needs a real LANGSMITH_API_KEY in .env")

    conn, embedder = db.connect(), make_embedder()
    lines = ["# Results", "", f"{date.today().isoformat()}, embeddings: `{embedder.name}`"
             + (f", LLM: `{config.GEMINI_MODEL}`" if args.llm else "") + ".", "",
             f'- **Tuning set:** {len(SETS["tuning"])} questions, used to improve the prompts and tool descriptions.',
             f'- **Fresh set:** {len(SETS["fresh"])} questions, written afterwards and not used for tuning. This is the fair score.', ""]
    if not config.GEMINI_API_KEY:
        lines += ["**These numbers come from the offline word-matching fallback, not from Gemini.** "
                  "They show the test works and how word matching behaves. They are not the design's real accuracy.", ""]
    lines += ["## Was the right tool found?", "", "| Questions | Tools | Search | In top 5 | In top 15 |", "|---|---|---|---|---|"]
    notes, llm_lines, llm, stopped = [], [], None, ""
    if args.llm:
        from agent.llm import GeminiLLM
        llm = GeminiLLM()
    for size in SIZES:                               # the last size stays loaded for the LLM test
        load(conn, embedder, size)
        retriever = ToolRetriever(conn, embedder)
        for set_name, questions in SETS.items():
            found, n = test_search(retriever, questions), len(questions)
            for mode in ("vector", "hybrid"):
                lines.append(f"| {set_name} | {size} | {mode} | {n - len(found[mode, config.TOP_K])}/{n} | {n - len(found[mode, config.WIDER_K])}/{n} |")
            if size == LLM_SIZE:
                notes += ["", f"## Not in the top 5 at {size} tools: {set_name} set", "",
                          *([f"- {m}" for m in found[config.SEARCH_MODE, config.TOP_K]] or ["None"])]
    for set_name in ("fresh", "tuning"):             # the fair score first, in case the daily limit stops the run
        questions, n = SETS[set_name], len(SETS[set_name])
        with_inputs = sum(bool(q.get("inputs")) for q in questions)
        try:
            for label, r in (test_llm(retriever, llm, questions) if llm else {}).items():
                llm_lines.append(f'| {set_name} | {label} | {r["right_tool"]}/{n} | {r["at_once"]}/{n} | '
                                 f'{r["right_inputs"]}/{with_inputs} | {r["errors"]} | {r["tokens"]} |')
                notes += ["", f"## Wrong tool or inputs: {set_name} set, LLM sees {label}", "", *([f"- {w}" for w in r["wrong"]] or ["None"])]
        except DailyLimit as error:
            stopped = f"{error} Finished answers are saved: run the same command again to continue."
            break
        if args.langsmith:
            record_in_langsmith(retriever, set_name, llm)
    if llm_lines:
        lines += ["", f"## Did the LLM choose the right tool and inputs? ({LLM_SIZE} tools)", "",
                  f"The LLM may search again before it picks a tool, as in the real chat (at most {MAX_CHOICES} decisions).", "",
                  "| Questions | LLM sees | Right tool | Without searching again | Right inputs | Errors | Input tokens per question |",
                  "|---|---|---|---|---|---|---|", *llm_lines]
    if stopped:
        lines += ["", f"**LLM test not finished.** {stopped}"]
    lines += notes
    text = "\n".join(lines) + "\n"
    (config.ROOT / "results" / "results.md").write_text(text)
    print(text)


if __name__ == "__main__":
    main()
