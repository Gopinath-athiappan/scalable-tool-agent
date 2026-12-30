"""Turn PayPal's public API files into tool entries (data/tools_paypal.json).

    git clone --depth 1 https://github.com/paypal/paypal-rest-api-specifications /tmp/paypal
    python scripts/build_tools.py /tmp/paypal/openapi

Also writes data/tools_synthetic.json: invented tools from other services, used only to test scale.
"""
import html
import json
import re
import sys
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
ORDER = ["Invoices", "Disputes", "Transaction Search", "Payments", "Payouts"]  # these fill the 50-tool test
SKIP = {"server.callback"}                     # PayPal calls this one; we cannot
READ_ONLY_POST = {"invoices.search-invoices", "invoices.generate-qr-code", "invoicing.generate-next-invoice-number",
                  "find.eligible.methods", "verify-webhook-signature.post"}
TOTAL = 500


def clean(text: str, limit: int) -> str:
    """Drop HTML and links, then keep whole sentences up to the limit."""
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text).replace("`", "")
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    return cut[: cut.rfind(". ") + 1] if ". " in cut else cut.rsplit(" ", 1)[0]


def resolve(node: dict, spec: dict) -> dict:
    """Follow $ref links and merge allOf parts, one level at a time."""
    while "$ref" in node:
        target = spec
        for part in node["$ref"].lstrip("#/").split("/"):
            target = target[part]
        node = {**target, **{k: v for k, v in node.items() if k != "$ref"}}
    for part in node.get("allOf", []):
        part = resolve(part, spec)
        node = {**part, **node, "properties": {**part.get("properties", {}), **node.get("properties", {})},
                "required": [*part.get("required", []), *node.get("required", [])]}
    return node


def simple(node: dict, spec: dict) -> dict:
    """Keep what the LLM needs: type, meaning and allowed values."""
    node = resolve(node, spec)
    out = {"type": node.get("type", "object"), "description": clean(node.get("description", ""), 160)}
    if len(node.get("enum", [])) in range(1, 31):         # very long lists would crowd the prompt
        out["enum"] = node["enum"]
    if out["type"] == "array":
        out["items"] = {"type": resolve(node.get("items", {}), spec).get("type", "object")}
    return out


def inputs(path_item: dict, op: dict, spec: dict) -> dict:
    props, required = {}, []
    for p in path_item.get("parameters", []) + op.get("parameters", []):
        p = resolve(p, spec)
        if p["in"] not in ("path", "query"):
            continue
        props[p["name"]] = simple({**p.get("schema", {}), "description": p.get("description", "")}, spec)
        if p["in"] == "path":
            props[p["name"]]["must_come_from"] = "chat"   # the LLM must not invent IDs
        if p.get("required"):
            required.append(p["name"])
    body = op.get("requestBody")
    if body:
        schema = resolve(next(iter(resolve(body, spec)["content"].values()))["schema"], spec)
        if schema.get("type") == "array":                 # PATCH calls send a list of changes
            props["changes"] = {"type": "array", "description": "List of JSON Patch changes", "items": {"type": "object"}}
            required.append("changes")
        for name, node in schema.get("properties", {}).items():
            if not resolve(node, spec).get("readOnly"):
                props.setdefault(name, simple(node, spec))
        required += [r for r in schema.get("required", []) if r in props and r not in required]
    return {"type": "object", "properties": props, "required": required}


def paypal_tools(folder: Path) -> list[dict]:
    overrides = json.loads((DATA / "tool_overrides.json").read_text())
    tools, names = [], set()
    for file in sorted(folder.glob("*.json")):
        spec = json.loads(file.read_text())
        category = spec["info"]["title"]
        for path, item in spec["paths"].items():
            for method in ("get", "post", "put", "patch", "delete"):
                op = item.get(method)
                if not op or op["operationId"] in SKIP:
                    continue
                name = re.sub(r"[^a-z0-9]+", "_", op["summary"].lower()).strip("_")[:60]
                if name in names:
                    name = re.sub(r"[^a-z0-9]+", "_", op["operationId"].lower())
                tool = {"name": name, "service": "paypal", "category": category,
                        "description": clean(op.get("description") or op["summary"], 300),
                        "method": method.upper(), "path": path, "input_schema": inputs(item, op, spec),
                        "needs_approval": method != "get" and op["operationId"] not in READ_ONLY_POST}
                tool |= overrides.get(op["operationId"], {})
                assert tool["name"] not in names, tool["name"]
                names.add(tool["name"])
                tools.append(tool)
    rank = {c: i for i, c in enumerate(ORDER)}
    return sorted(tools, key=lambda t: rank.get(t["category"], len(ORDER)))   # stable sort


OTHER = {
    "accounting": "invoice bill expense refund payment account tax_report",
    "crm": "contact company deal lead note pipeline activity",
    "helpdesk": "ticket agent macro queue customer_message survey article",
    "calendar": "event meeting_room reminder attendee schedule holiday booking",
    "hr": "employee leave_request payslip job_opening candidate timesheet review",
    "storage": "file folder share_link version backup bucket permission",
    "inventory": "product warehouse stock_level supplier purchase_order return_item barcode",
    "marketing": "campaign email_template audience coupon landing_page ad_group form",
    "messaging": "channel message thread user_group notification webhook bot",
}
ACTIONS = {
    "create": ("POST", "Create a new {r} in {s}."), "list": ("GET", "List every {r} in {s}, newest first."),
    "get": ("GET", "Show the details of one {r} in {s}."), "update": ("PATCH", "Change an existing {r} in {s}."),
    "delete": ("DELETE", "Remove a {r} from {s}."), "search": ("GET", "Search {s} for a {r} by text or date."),
    "export": ("GET", "Export {r} records from {s} to a file."),
}


def synthetic_tools(count: int) -> list[dict]:
    tools = []
    for resource_number in range(7):
        for service, resources in OTHER.items():
            resource = resources.split()[resource_number]
            for action, (method, text) in ACTIONS.items():
                one = action in ("get", "update", "delete")
                name = f"{service}_{action}_{resource}"
                key = {"id": {"type": "string", "description": "Record ID", "must_come_from": "chat"}} if one else \
                      {"text": {"type": "string", "description": "Text to use"}}
                tools.append({
                    "name": name, "service": service, "category": resource.replace("_", " ").capitalize(),
                    "description": text.format(r=resource.replace("_", " "), s=service), "method": method,
                    "path": f"/{service}/{resource}" + ("/{id}" if one else ""),
                    "input_schema": {"type": "object", "properties": key, "required": ["id"] if one else []},
                    "needs_approval": method != "GET"})
    assert len(tools) >= count
    return tools[:count]


if __name__ == "__main__":
    real = paypal_tools(Path(sys.argv[1]))
    extra = synthetic_tools(TOTAL - len(real))
    (DATA / "tools_paypal.json").write_text(json.dumps(real, indent=1, ensure_ascii=False) + "\n")
    (DATA / "tools_synthetic.json").write_text(json.dumps(extra, indent=1) + "\n")
    print(f"{len(real)} PayPal tools + {len(extra)} synthetic tools")
