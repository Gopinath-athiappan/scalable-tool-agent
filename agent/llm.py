"""The LLM has two jobs: choose a tool, and write text for the user."""
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, trim_messages

from . import config
from .limits import with_wait


def for_llm(tool: dict) -> dict:
    """Show the LLM a tool in the common function format, without our own rules such as must_come_from."""
    keep = ("type", "description", "enum", "items")
    schema = tool["input_schema"]
    required = schema.get("required", [])
    inputs = {n: {k: v for k, v in p.items() if k in keep} for n, p in schema.get("properties", {}).items()}
    if "service" in tool:
        # Show a service tool's required inputs as optional. Otherwise the LLM avoids the right tool, or
        # invents a value, when the user left something out. check_inputs still requires them and asks.
        for name in required:
            inputs[name]["description"] = (inputs[name].get("description", "") +
                                           " Needed, but leave it out if the user has not given it; they will be asked.").strip()
        required = []
    return {"type": "function", "function": {
        "name": tool["name"], "description": tool["description"],
        "parameters": {"type": "object", "required": required, "properties": inputs}}}


class GeminiLLM:
    name = "gemini"

    def __init__(self):
        from langchain_google_genai import ChatGoogleGenerativeAI
        self.model = ChatGoogleGenerativeAI(
            model=config.GEMINI_MODEL, google_api_key=config.GEMINI_API_KEY, max_retries=1)

    def choose(self, prompt: str, messages: list, tools: list[dict]) -> AIMessage:
        # Long chats: send only the most recent messages, starting at a user message.
        recent = trim_messages(messages, max_tokens=40, token_counter=len, strategy="last", start_on="human")
        model = self.model.bind_tools([for_llm(t) for t in tools])
        return with_wait(lambda: model.invoke([SystemMessage(prompt), *(recent or messages)]))

    def write(self, prompt: str, facts: str, kind: str) -> str:
        return with_wait(lambda: self.model.invoke([SystemMessage(prompt), HumanMessage(facts)])).text


def make_llm():
    if config.GEMINI_API_KEY:
        return GeminiLLM()
    from .offline_llm import OfflineLLM
    return OfflineLLM()
