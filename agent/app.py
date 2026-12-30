"""Joins the parts together and gives the rest of the program one method: send()."""
import sqlite3

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from . import config, db
from .embeddings import make_embedder
from .graph import build_graph
from .llm import make_llm
from .load_data import ensure_loaded
from .paypal_mock import MockPayPal
from .retriever import ToolRetriever
from .tools import ToolRunner


class Agent:
    def __init__(self, llm=None, embedder=None, paypal=None):
        self.conn = db.connect()
        self.embedder = embedder or make_embedder()
        ensure_loaded(self.conn, self.embedder)
        self.llm = llm or make_llm()
        self.paypal = paypal or MockPayPal()
        self.retriever = ToolRetriever(self.conn, self.embedder)
        runner = ToolRunner(self.conn, self.retriever, self.embedder, self.paypal)
        # LangGraph gets its own connection, so its saves never mix with ours.
        self.saver = SqliteSaver(sqlite3.connect(config.DB_PATH, check_same_thread=False))
        self.graph = build_graph(self.conn, self.llm, self.retriever, runner, self.saver)

    def send(self, text: str, chat: str = "main", on_step=None) -> dict:
        """Send one user message. Returns {"kind": "reply" | "question" | "approval", "text": ...}."""
        # thread_id tells LangGraph which saved chat to continue.
        settings = {"configurable": {"thread_id": chat}, "recursion_limit": 100}
        saved = self.graph.get_state(settings)
        if saved.interrupts:
            data = Command(resume=text)          # the agent was waiting for this answer
        else:
            new = HumanMessage(text, additional_kwargs={"new_request": True})
            data = {"messages": [*self._close_open_calls(saved.values.get("messages", [])), new],
                    "request": text, "chat": chat, "log_id": db.log_start(self.conn, chat, text),
                    "call": None, "missing": [], "question": "", "steps": 0, "searches": 0, "results": [], "pre_approved": []}
        try:
            for update in self.graph.stream(data, settings, stream_mode="updates"):
                for box, change in update.items():
                    if box == "__interrupt__":
                        return dict(change[0].value)
                    if on_step:
                        on_step(box, change or {})
        except Exception as error:   # for example, the LLM service is down
            log_id = self.graph.get_state(settings).values.get("log_id")
            if log_id:
                db.log_update(self.conn, log_id, status="Failed", detail=type(error).__name__)
            raise
        return {"kind": "reply", "text": self.graph.get_state(settings).values["messages"][-1].text}

    @staticmethod
    def _close_open_calls(messages: list) -> list:
        """If the last request crashed after a tool call was chosen, give that call a result.

        LLMs reject a chat in which a tool call has no answer.
        """
        answered = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
        return [ToolMessage('{"ok": false, "error": "Interrupted before it finished"}', name=c["name"], tool_call_id=c["id"])
                for m in messages if isinstance(m, AIMessage) for c in m.tool_calls if c["id"] not in answered]
