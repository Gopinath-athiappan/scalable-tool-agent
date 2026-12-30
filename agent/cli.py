"""Terminal chat.   python -m agent.cli"""
import argparse

from . import config
from .app import Agent


def describe(box: str, change: dict) -> str | None:
    """One short line per step, showing what the agent is doing."""
    if box == "find_tools" and change.get("active_tools"):
        return "found: " + ", ".join(change["active_tools"][:5])
    if box == "choose_tool" and change.get("call"):
        return "chose: " + change["call"]["name"]
    if box == "ask_user":
        return "an input is missing"
    if box == "run_tool":
        last = change["results"][-1]
        return f'{last["tool"]}: {"done" if last["result"]["ok"] else "failed"}'
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Chat with the agent")
    parser.add_argument("--chat", default="main", help="chat name; use the same name to continue a chat")
    parser.add_argument("--quiet", action="store_true", help="hide the steps")
    args = parser.parse_args()
    if config.GEMINI_API_KEY:
        print("Preparing. The first run with a new key can take 1 to 2 minutes.")
    try:
        agent = Agent()
    except Exception as error:
        raise SystemExit(f"Could not start: {type(error).__name__}: {str(error)[:400]}")
    print(f"{len(agent.retriever.tools)} tools | LLM: {config.GEMINI_MODEL if config.GEMINI_API_KEY else 'offline rules'}"
          f" | LangSmith: {'on' if config.LANGSMITH_ON else 'off'} | PayPal: mock data")
    print("Type a request, or 'exit' to stop.\n")

    def show(box, change):
        line = describe(box, change)
        if line and not args.quiet:
            print(f"   . {line}")

    while True:
        try:
            text = input("You:   ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if text.lower() in ("exit", "quit"):
            break
        if not text:
            continue
        try:
            answer = agent.send(text, args.chat, show)
        except Exception as error:  # keep the chat alive if the LLM service fails
            print(f"Error: {type(error).__name__}: {error}\n")
            continue
        print("Agent: " + answer["text"] + (" (yes/no)" if answer["kind"] == "approval" else "") + "\n")


if __name__ == "__main__":
    main()
