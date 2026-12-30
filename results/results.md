# Results

2026-12-30, embeddings: `gemini-embedding-2-768`, LLM: `gemini-3.5-flash-lite`.

- **Tuning set:** 30 questions, used to improve the prompts and tool descriptions.
- **Fresh set:** 20 questions, written afterwards and not used for tuning. This is the fair score.

## Was the right tool found?

| Questions | Tools | Search | In top 5 | In top 15 |
|---|---|---|---|---|
| tuning | 50 | vector | 30/30 | 30/30 |
| tuning | 50 | hybrid | 24/30 | 30/30 |
| fresh | 50 | vector | 20/20 | 20/20 |
| fresh | 50 | hybrid | 15/20 | 20/20 |
| tuning | 114 | vector | 30/30 | 30/30 |
| tuning | 114 | hybrid | 23/30 | 28/30 |
| fresh | 114 | vector | 20/20 | 20/20 |
| fresh | 114 | hybrid | 14/20 | 17/20 |
| tuning | 500 | vector | 30/30 | 30/30 |
| tuning | 500 | hybrid | 22/30 | 28/30 |
| fresh | 500 | vector | 19/20 | 19/20 |
| fresh | 500 | hybrid | 12/20 | 15/20 |

## Did the LLM choose the right tool and inputs? (500 tools)

The LLM may search again before it picks a tool, as in the real chat (at most 3 decisions).

| Questions | LLM sees | Right tool | Without searching again | Right inputs | Errors | Input tokens per question |
|---|---|---|---|---|---|---|
| fresh | top 5 | 15/20 | 15/20 | 12/17 | 0 | 2019 |
| fresh | all tools | 16/20 | 15/20 | 13/17 | 0 | 44872 |
| tuning | top 5 | 29/30 | 28/30 | 9/10 | 0 | 2189 |
| tuning | all tools | 21/30 | 19/30 | 7/10 | 0 | 45582 |

## Not in the top 5 at 500 tools: tuning set

None

## Not in the top 5 at 500 tools: fresh set

- What did we bring in between 1 and 15 November 2026?

## Wrong tool or inputs: fresh set, LLM sees top 5

- What did we bring in between 1 and 15 November 2026? -> inventory_list_purchase_order {"text": ""}
- Open INV2-63 so I can read it -> accounting_get_invoice {"id": "INV2-63"}
- I logged a cash payment on INV2-71 by mistake, take it off -> accounting_delete_payment {}
- I don't want to fight case PP-D-78, take the blame for it -> no tool {}
- Why was payout item ITEM-3 rejected? -> no tool {}

## Wrong tool or inputs: fresh set, LLM sees all tools

- The draft INV2-41 looks good, let the client have it -> search_for_invoices {"invoice_number": "INV2-41"}
- Open INV2-63 so I can read it -> accounting_get_invoice {"id": "INV2-63"}
- I gave the customer cash back for INV2-70, add that to the invoice -> search_for_invoices {"invoice_number": "INV2-70"}
- I logged a cash payment on INV2-71 by mistake, take it off -> search_for_invoices {"invoice_number": "INV2-71"}

## Wrong tool or inputs: tuning set, LLM sees top 5

- What does invoice INV2-90 say? -> accounting_get_invoice {"id": "INV2-90"}

## Wrong tool or inputs: tuning set, LLM sees all tools

- Nudge the customer who hasn't paid invoice INV2-77 yet -> search_for_invoices {"invoice_number": "INV2-77"}
- I made a mistake, call off invoice INV2-88 that already went out -> search_for_invoices {"invoice_number": "INV2-88"}
- What does invoice INV2-90 say? -> accounting_search_invoice {"text": "INV2-90"}
- Throw away the draft invoice I made this morning -> search_for_invoices {"creation_date_range": "2026-12-30T00:00:00Z..2026-12-30T23:59:59Z", "status": ["DRAFT"]}
- PayPal sided with the buyer and I want to challenge that decision -> list_disputes {}
- The buyer is right, just let them win the claim -> no tool {}
- Write to the buyer about the dispute -> list_disputes {}
- The faulty item from the dispute has come back to us -> list_disputes {"only_open": true}
- Did yesterday's bulk payout finish? -> list_invoices {"page": 1}
