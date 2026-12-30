# Results

30 questions, 2026-12-30, embeddings: `offline-word-hash`.

**These numbers come from the offline word-matching fallback, not from Gemini.** They show the test works and how word matching behaves. They are not the design's real accuracy.

## Was the right tool found?

| Tools | Search | In top 5 | In top 15 |
|---|---|---|---|
| 50 | vector | 19/30 | 22/30 |
| 50 | hybrid | 19/30 | 22/30 |
| 114 | vector | 17/30 | 21/30 |
| 114 | hybrid | 17/30 | 21/30 |
| 500 | vector | 15/30 | 19/30 |
| 500 | hybrid | 15/30 | 19/30 |

## Missed at 500 tools (hybrid, top 5)

- What was my total sales volume last month?
- Is there a dispute open from user_123?
- Bill my client 200 dollars for the logo work
- Nudge the customer who hasn't paid invoice INV2-77 yet
- I made a mistake, call off invoice INV2-88 that already went out
- Show me the invoice layouts I have saved
- Save a new reusable invoice layout
- Tell me more about dispute PP-D-1234
- PayPal sided with the buyer and I want to challenge that decision
- How much money is in my PayPal account right now?
- Give the customer their money back for payment 3C67
- Did refund 1JU0 go through?
- Release the hold on the customer's card
- Pay 30 freelancers in one go
- Which ways to pay can this shopper use?
