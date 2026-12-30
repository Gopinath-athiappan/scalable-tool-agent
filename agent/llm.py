"""The LLM has two jobs: choose a tool, and write text for the user."""
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, trim_messages

from . import config
from .limits import with_wait


def for_llm(tool: dict) -> dict:
    """Show the LLM a tool in the common function format, without our own rules such as must_come_from."""
    keep = ("type", "description", "enum", "items")
    schema = tool["input_schema"]
    # Inputs that only the user or an earlier result can give are shown as optional. Otherwise the LLM
    # avoids the right tool, or invents a value. check_inputs still requires them and asks the user.
    given = {n for n, p in schema.get("properties", {}).items() if p.get("must_come_from")}
    return {"type": "function", "function": {
        "name": tool["name"], "description": tool["description"],
        "parameters": {"type": "object", "required": [n for n in schema.get("required", []) if n not in given],
                       "properties": {n: {k: v for k, v in p.items() if k in keep}
                                      for n, p in schema.get("properties", {}).items()}}}}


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
