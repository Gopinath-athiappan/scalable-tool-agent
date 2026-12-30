"""A mock PayPal. It keeps invoices in memory and never touches the network or real money.

To go live, write a class with the same request() method that calls PayPal's sandbox.
"""
import re
from datetime import date, timedelta


class ApiError(Exception):
    """PayPal answered and said no. Trying again will not help."""


class ApiTimeout(Exception):
    """No answer came back. The action may or may not have happened."""


class MockPayPal:
    def __init__(self):
        self.invoices: dict[str, dict] = {}
        self.answers: dict[str, dict] = {}   # request ID -> earlier answer
        self.calls: list[tuple[str, str]] = []
        self.timeouts: list[str] = []        # tests add "before" or "after"
        self.disputes = [
            {"dispute_id": "PP-D-1001", "buyer_id": "user_123", "status": "OPEN",
             "reason": "MERCHANDISE_OR_SERVICE_NOT_RECEIVED", "amount": "35.00 USD"},
            {"dispute_id": "PP-D-1002", "buyer_id": "user_456", "status": "RESOLVED",
             "reason": "DUPLICATE_TRANSACTION", "amount": "12.50 USD"}]

    def request(self, method: str, path: str, body: dict, request_id: str) -> dict:
        self.calls.append((method, path))
        if request_id in self.answers:       # the same request again: return the first answer, act once
            return self.answers[request_id]
        fault = self.timeouts.pop(0) if self.timeouts else None
        if fault == "before":
            raise ApiTimeout("PayPal did not answer")
        answer = self._handle(method, path, body)
        if method != "GET":
            self.answers[request_id] = answer
        if fault == "after":
            raise ApiTimeout("PayPal did not answer")
        return answer

    def _handle(self, method: str, path: str, body: dict) -> dict:
        if (method, path) == ("POST", "/v2/invoicing/invoices"):
            invoice_id = f"INV2-{len(self.invoices) + 1:04d}"
            self.invoices[invoice_id] = {"id": invoice_id, "status": "DRAFT", **body}
            return {"id": invoice_id, "status": "DRAFT"}
        match = re.fullmatch(r"/v2/invoicing/invoices/([^/]+)(/send)?", path)
        if match and (method == "GET" or match[2]):
            invoice = self.invoices.get(match[1])
            if invoice is None:
                raise ApiError(f"Invoice {match[1]} was not found")
            if match[2]:
                invoice["status"] = "SENT"
                return {"id": invoice["id"], "status": "SENT"}
            return invoice
        if (method, path) == ("GET", "/v2/invoicing/invoices"):
            return {"items": list(self.invoices.values())}
        if path == "/v1/customer/disputes":
            return {"items": self.disputes}
        if path == "/v1/reporting/transactions":
            return {"transaction_details": self._transactions(body["start_date"][:10], body["end_date"][:10])}
        # The other PayPal APIs have no mock data yet, so say that instead of inventing a result.
        raise ApiError("This demo has no sample data for that action")

    @staticmethod
    def _transactions(start: str, end: str) -> list[dict]:
        day, last = date.fromisoformat(start), min(date.fromisoformat(end), date.today())
        sample = {3: "120.00", 9: "75.50", 14: "310.25", 21: "49.99", 22: "-49.99", 27: "200.00"}
        out = []
        while day <= last:
            if day.day in sample:
                out.append({"date": day.isoformat(), "status": "S", "currency": "USD", "value": sample[day.day]})
            day += timedelta(days=1)
        return out
