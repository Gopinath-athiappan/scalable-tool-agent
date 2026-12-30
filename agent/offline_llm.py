"""An offline fallback for the LLM, used without a Gemini key.

It is NOT an LLM. It follows a few fixed rules, enough to run the sample requests
and the tests with no key. Any other request gets an honest "I can't do that offline".
"""
import json
import re
import uuid
from datetime import date, timedelta

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

CURRENCY = {"$": "USD", "₹": "INR", "€": "EUR", "£": "GBP"}


def call(name: str, **args) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": uuid.uuid4().hex}])


DONE = AIMessage(content="DONE")


class OfflineLLM:
    name = "offline rules"

    def choose(self, prompt: str, messages: list, tools: list[dict]) -> AIMessage:
        names = {t["name"] for t in tools}
        # The current request starts at the last message marked by the app as a new request.
        start = max(i for i, m in enumerate(messages) if isinstance(m, HumanMessage) and m.additional_kwargs.get("new_request"))
        now = messages[start:]
        text = " ".join(m.content for m in now if isinstance(m, HumanMessage))
        low = text.lower()
        results = [(m.name, json.loads(m.content)) for m in now if isinstance(m, ToolMessage)]
        done = dict(results)
        if any(not r.get("ok") and not r.get("try_again") for _, r in results):
            return DONE

        if re.search(r"\b(status|happened)\b.*\blast request\b", low):
            return DONE if "system_search" in done else call("system_search", about="past_requests")
        if re.search(r"\b(what|which) tools\b", low):
            return DONE if "system_search" in done else call("system_search", about="tools", query=text)
        if re.match(r"(how|why|what does|what are|what is a)\b", low):
            return DONE if "search_articles" in done else call("search_articles", query=text)

        if "invoice" in low and re.search(r"\b(send|create|make)\b", low):
            made = done.get("create_invoice", {})
            send = "send" in low and not re.search(r"(don.?t|do not|without) send", low)
            if made.get("ok"):
                if send and "send_invoice" not in done:
                    return call("send_invoice", invoice_id=made["id"])
                return DONE
            args = {"send_now": send}
            if amounts := list(re.finditer(r"([$₹€£])\s?(\d+(?:\.\d+)?)", text)):
                money = amounts[-1]          # the newest amount, if the user changed it
                args |= {"amount": float(money[2]), "currency": CURRENCY[money[1]]}
            if email := re.search(r"[\w.+-]+@[\w-]+\.[\w.-]*\w", text):
                args["recipient_email"] = email[0]
            return self._use("create_invoice", names, done, args, "create a draft invoice")
        if "sales" in low:
            last = date.today().replace(day=1) - timedelta(days=1)
            args = {"start_date": last.replace(day=1).isoformat(), "end_date": last.isoformat()}
            return self._use("list_transactions", names, done, args, "list transactions")
        if "dispute" in low:
            args = {"only_open": "open" in low}
            if buyer := re.search(r"\buser_\w+", text):
                args["buyer_id"] = buyer[0]
            return self._use("list_disputes", names, done, args, "list disputes")
        return DONE

    @staticmethod
    def _use(name, names, done, args, search_words) -> AIMessage:
        if done.get(name, {}).get("ok"):
            return DONE
        return call(name, **args) if name in names else call("search_tools", query=search_words)

    def write(self, prompt: str, facts: str, kind: str) -> str:
        data = json.loads(facts)
        if kind == "ask_user":
            asks = {"recipient_email": "Who should I send it to? Please give their email address.",
                    "amount": "How much should it be for?", "currency": "Which currency should I use?"}
            return " ".join(asks.get(m, f"What is the {m.replace('_', ' ')}?") for m in data["missing"])
        if not data["results"]:
            return "I can't do that offline. Without a Gemini key I only handle the sample requests in the README."
        name, r = data["results"][-1]["tool"], data["results"][-1]["result"]
        if not r.get("ok"):
            return f"That didn't go through: {r.get('error', 'unknown error')}."
        if name == "create_invoice":
            return f"I created draft invoice {r['id']}. It has not been sent."
        if name == "send_invoice":
            return f"Done. Invoice {r['id']} was sent."
        if name == "list_transactions":
            total = ", ".join(f"{v} {c}" for c, v in r["sales_total"].items()) or "nothing"
            return f"From {r['from']} to {r['to']} you sold {total}, across {r['number_of_sales']} sales."
        if name == "list_disputes":
            return "; ".join(f"Dispute {d['dispute_id']} from {d['buyer_id']} is {d['status'].lower()} ({d['amount']})"
                             for d in r["disputes"]) + "." if r["count"] else "I found no matching disputes."
        if name == "search_articles":
            return r["passages"][0]["text"]
        if "tools" in r:
            return "I can use: " + ", ".join(t["name"] for t in r["tools"]) + "."
        if past := r.get("newest_first"):
            return f"Your last request, \"{past[0]['request']}\", has the status: {past[0]['status']}."
        return "This chat has no earlier requests."
