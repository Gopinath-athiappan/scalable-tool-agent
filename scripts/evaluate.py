"""Does the design hold up as tools grow from 50 to 500?

    python -m scripts.evaluate              # search only, works without keys
    python -m scripts.evaluate --llm        # also: right tool chosen, right inputs? (needs a Gemini key)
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
from agent.retriever import ToolRetriever                 # noqa: E402
from agent.tools import BUILT_IN                          # noqa: E402

SIZES = (50, 114, 500)
LLM_SIZES = (500, 50)
QUESTIONS = json.loads((config.DATA / "test_questions.json").read_text())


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


def test_search(retriever) -> dict:
    out = {}
    for mode in ("vector", "hybrid"):
        for k in (config.TOP_K, config.WIDER_K):
            out[mode, k] = [q["question"] for q in QUESTIONS
                            if not right_tool_found(retriever.search(q["question"], k, mode=mode), q)]
    return out


def first_choice(llm, tools: list[dict], question: str) -> dict:
    """The first tool the LLM picks and the inputs it fills in. Nothing is run.

    Gemini's answers are saved, so a run stopped by the daily limit can continue later.
    """
    if llm.name != "gemini":
        return ask_first_choice(llm, tools, question)
    # A changed tool or prompt gives a new key, so old answers are never mixed with new ones.
    setup = json.dumps([tools, db.load_prompt(db.connect(), "choose_tool")], sort_keys=True)
    cache, key = Cache("choices"), f"{config.GEMINI_MODEL}|{date.today():%Y-%m}|{hashlib.sha256(setup.encode()).hexdigest()}|{question}"
    saved = cache.get(key)
    if saved is None:
        saved = json.dumps(ask_first_choice(llm, tools, question))
        cache.put(key, saved)
    return json.loads(saved)


def ask_first_choice(llm, tools: list[dict], question: str) -> dict:
    from langchain_core.messages import HumanMessage
    # The same prompt and built-in tools as in the real chat, so the scores describe the real agent.
    prompt = get_prompt(db.connect(), "choose_tool")
    answer = llm.choose(prompt, [HumanMessage(question, additional_kwargs={"new_request": True})], [*tools, *BUILT_IN.values()])
    call = answer.tool_calls[0] if answer.tool_calls else {"name": "", "args": {}}
    return {"tool": call["name"], "inputs": call["args"], "tokens": (answer.usage_metadata or {}).get("input_tokens", 0)}


def test_llm(retriever, llm) -> dict:
    """Top 5 only, compared with showing the LLM every tool."""
    out = {}
    for label, pick in (("top 5", retriever.search), ("all tools", lambda text: retriever.tools)):
        score = {"right_tool": 0, "right_inputs": 0, "errors": 0, "tokens": 0}
        for q in QUESTIONS:
            try:
                choice = first_choice(llm, pick(q["question"]), q["question"])
            except DailyLimit:
                raise
            except Exception as error:
                score["errors"] += 1
                print(f"  {label}: {type(error).__name__}: {str(error)[:120]}")
                continue
            right = choice["tool"] in q["tools"]
            score["right_tool"] += right
            score["right_inputs"] += bool(q.get("inputs")) and right and inputs_right(expected_inputs(q), choice["inputs"])
            score["tokens"] += choice["tokens"]
        out[label] = {**score, "tokens": score["tokens"] // len(QUESTIONS)}
    return out


def langsmith_parts(retriever, llm=None):
    """What to run for each question, and how to score it."""
    def answer(inputs: dict) -> dict:
        tools = retriever.search(inputs["question"])
        out = {"found": [t["name"] for t in tools]}
        return out | first_choice(llm, tools, inputs["question"]) if llm else out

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


def record_in_langsmith(retriever, size: int, llm=None) -> None:
    from langsmith import Client
    client, name = Client(), "tool-questions-with-inputs"
    if not client.has_dataset(dataset_name=name):
        dataset = client.create_dataset(name)
        client.create_examples(dataset_id=dataset.id, examples=[
            {"inputs": {"question": q["question"]}, "outputs": {"tools": q["tools"], "inputs": q.get("inputs", {})}}
            for q in QUESTIONS])
    answer, scorers = langsmith_parts(retriever, llm)
    client.evaluate(answer, data=name, evaluators=scorers, experiment_prefix=f"{size}-tools")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--llm", action="store_true")
    parser.add_argument("--langsmith", action="store_true")
    args = parser.parse_args()
    if args.llm and not config.GEMINI_API_KEY:
        parser.error("--llm needs a real GEMINI_API_KEY in .env")
    if args.langsmith and not config.LANGSMITH_ON:
        parser.error("--langsmith needs a real LANGSMITH_API_KEY in .env")

    conn, embedder, n = db.connect(), make_embedder(), len(QUESTIONS)
    lines = ["# Results", "", f"{n} questions, {date.today().isoformat()}, embeddings: `{embedder.name}`.", ""]
    if not config.GEMINI_API_KEY:
        lines += ["**These numbers come from the offline word-matching fallback, not from Gemini.** "
                  "They show the test works and how word matching behaves. They are not the design's real accuracy.", ""]
    lines += ["## Was the right tool found?", "", "| Tools | Search | In top 5 | In top 15 |", "|---|---|---|---|"]
    misses, llm_lines, llm, stopped = [], [], None, ""
    if args.llm:
        from agent.llm import GeminiLLM
        llm = GeminiLLM()
    with_inputs = sum(bool(q.get("inputs")) for q in QUESTIONS)
    for size in SIZES:
        load(conn, embedder, size)
        retriever = ToolRetriever(conn, embedder)
        found = test_search(retriever)
        for mode in ("vector", "hybrid"):
            lines.append(f"| {size} | {mode} | {n - len(found[mode, config.TOP_K])}/{n} | {n - len(found[mode, config.WIDER_K])}/{n} |")
        misses = found[config.SEARCH_MODE, config.TOP_K]
        if args.langsmith and not llm:
            record_in_langsmith(retriever, size)
    # The free tier allows few LLM calls a day, so ask only at the two sizes that matter, the largest first.
    for size in LLM_SIZES if llm else ():
        load(conn, embedder, size)
        retriever = ToolRetriever(conn, embedder)
        try:
            for label, r in test_llm(retriever, llm).items():
                llm_lines.append(f'| {size} | {label} | {r["right_tool"]}/{n} | {r["right_inputs"]}/{with_inputs} | {r["errors"]} | {r["tokens"]} |')
        except DailyLimit as error:
            stopped = f"{error} Finished answers are saved: run the same command again to continue."
            break
        if args.langsmith:
            record_in_langsmith(retriever, size, llm)
    if llm_lines:
        lines += ["", "## Did the LLM choose the right tool and inputs?", "",
                  "| Tools | LLM sees | Right tool | Right inputs | Errors | Input tokens per question |",
                  "|---|---|---|---|---|---|", *llm_lines]
    if stopped:
        lines += ["", f"**LLM test not finished.** {stopped}"]
    lines += ["", f"## Missed at {SIZES[-1]} tools ({config.SEARCH_MODE}, top 5)", "", *([f"- {m}" for m in misses] or ["None"])]
    text = "\n".join(lines) + "\n"
    (config.ROOT / "results" / "results.md").write_text(text)
    print(text)


if __name__ == "__main__":
    main()
