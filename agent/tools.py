"""Run a tool call: the three built-in tools, or a service API with safe retries."""
import re
import time
import uuid
from decimal import Decimal

from . import config
from .paypal_mock import ApiError, ApiTimeout
from .retriever import search_articles

# Built-in tools. The LLM can always see these; service APIs appear only when a search finds them.
BUILT_IN = {t["name"]: t for t in [
    {"name": "search_tools", "needs_approval": False,
     "description": "Search the tool catalogue again. Use only when no current tool can do the next step.",
     "input_schema": {"type": "object", "required": ["query"], "properties": {
         "query": {"type": "string", "description": "What the tool should do, such as 'list customer disputes'"}}}},
    {"name": "search_articles", "needs_approval": False,
     "description": "Search product guides to answer how-to, policy and meaning questions.",
     "input_schema": {"type": "object", "required": ["query"], "properties": {
         "query": {"type": "string", "description": "The question to look up"}}}},
    {"name": "system_search", "needs_approval": False,
     "description": "Answer questions about this agent: which tools it has, or the status of past requests.",
     "input_schema": {"type": "object", "required": ["about"], "properties": {
         "about": {"type": "string", "enum": ["tools", "past_requests"], "description": "What to look up"},
         "query": {"type": "string", "description": "For tools: the topic, such as 'managing invoices'"}}}},
]}


# --- Small translators between simple inputs and PayPal's format -------------

def invoice_body(args: dict) -> dict:
    money = {"currency_code": args["currency"], "value": f'{args["amount"]:.2f}'}
    return {"detail": {"currency_code": args["currency"], "note": args.get("note", "")},
            "primary_recipients": [{"billing_info": {"email_address": args["recipient_email"]}}],
            "items": [{"name": args.get("note") or "Invoice total", "quantity": "1", "unit_amount": money}]}


def transaction_query(args: dict) -> dict:
    return {"start_date": f'{args["start_date"]}T00:00:00Z', "end_date": f'{args["end_date"]}T23:59:59Z'}


def sales_totals(answer: dict, args: dict) -> dict:
    """Code adds the numbers up. An LLM can get arithmetic wrong."""
    sales, refunds, count = {}, {}, 0
    for t in answer["transaction_details"]:
        value = Decimal(t["value"])
        if t["status"] != "S":
            continue
        side = sales if value > 0 else refunds
        side[t["currency"]] = side.get(t["currency"], Decimal(0)) + abs(value)
        count += value > 0
    return {"from": args["start_date"], "to": args["end_date"], "number_of_sales": count,
            "sales_total": {c: str(v) for c, v in sales.items()}, "refund_total": {c: str(v) for c, v in refunds.items()}}


def filter_disputes(answer: dict, args: dict) -> dict:
    found = [d for d in answer["items"]
             if args.get("buyer_id") in (None, d["buyer_id"]) and not (args.get("only_open") and d["status"] == "RESOLVED")]
    return {"count": len(found), "disputes": found}


TO_API = {"create_invoice": invoice_body, "list_transactions": transaction_query, "list_disputes": lambda a: {}}
FROM_API = {"list_transactions": sales_totals, "list_disputes": filter_disputes}


class ToolRunner:
    def __init__(self, conn, retriever, embedder, paypal):
        self.conn, self.retriever, self.embedder, self.paypal = conn, retriever, embedder, paypal

    def run(self, tool: dict, args: dict, chat: str, log_id: int) -> dict:
        if tool["name"] == "search_articles":
            return {"ok": True, "passages": search_articles(self.conn, self.embedder, args["query"])}
        if tool["name"] == "system_search":
            return self.system_search(args, chat, log_id)
        return self.call_service(tool, args)

    def system_search(self, args: dict, chat: str, log_id: int) -> dict:
        if args["about"] == "tools":
            found = self.retriever.search(args.get("query") or "tools", k=8)
            return {"ok": True, "tools": [{"name": t["name"], "description": t["description"]} for t in found]}
        # A normal database query: this chat's earlier requests, newest first, without the current one.
        rows = self.conn.execute(
            "SELECT request, tool, status, detail, time FROM request_log WHERE chat = ? AND id < ? ORDER BY id DESC LIMIT 3",
            (chat, log_id)).fetchall()
        return {"ok": True, "newest_first": [dict(r) for r in rows]}

    def call_service(self, tool: dict, args: dict) -> dict:
        if tool["service"] != "paypal":
            return {"ok": False, "error": f'{tool["service"]} is not connected; its tools only test search at scale'}
        path = re.sub(r"\{(\w+)\}", lambda m: str(args[m[1]]), tool["path"])
        in_path = re.findall(r"\{(\w+)\}", tool["path"])
        body = TO_API.get(tool["name"], lambda a: {k: v for k, v in a.items() if k not in in_path})(args)
        request_id = str(uuid.uuid4())       # the same ID on every retry, so the action cannot happen twice
        for attempt in range(1, config.MAX_RETRIES + 1):
            try:
                answer = self.paypal.request(tool["method"], path, body, request_id)
                break
            except ApiError as error:
                return {"ok": False, "error": str(error)}
            except ApiTimeout as error:
                if tool["name"] == "send_invoice" and self.already_sent(args["invoice_id"]):
                    answer = {"id": args["invoice_id"], "status": "SENT"}
                    break
                if attempt == config.MAX_RETRIES:
                    return {"ok": False, "error": f"{error} after {attempt} attempts, so the result is unknown"}
                time.sleep(config.RETRY_WAIT * 2 ** (attempt - 1))
        shape = FROM_API.get(tool["name"])
        return {"ok": True, **(shape(answer, args) if shape else answer)}

    def already_sent(self, invoice_id: str) -> bool:
        try:
            invoice = self.paypal.request("GET", f"/v2/invoicing/invoices/{invoice_id}", {}, str(uuid.uuid4()))
            return invoice["status"] == "SENT"
        except (ApiError, ApiTimeout):
            return False
