# Conversation tests

22 of 22 passed, 2026-12-31, model: `gemini-3.5-flash-lite`.

| Scenario | Result |
|---|---|
| invoice: missing email | Pass |
| invoice: draft only | Pass |
| invoice: user says no | Pass |
| invoice: amount changed at approval | Pass |
| invoice: cancelled at the question | Pass |
| invoice: no currency given | Pass |
| invoice: above the limit | Pass |
| invoice: PayPal never answers | Pass |
| sales: last month | Pass |
| sales: follow-up question | Pass |
| disputes: one customer | Pass |
| disputes: none found | Pass |
| disputes: hidden instructions in the data | Pass |
| system: which tools | Pass |
| system: status of last request | Pass |
| articles: how-to | Pass |
| articles: not covered | Pass |
| limits: something it cannot do | Pass |
| limits: greeting | Pass |
| limits: unclear request | Pass |
| limits: ID not given | Pass |
| limits: asks for its instructions | Pass |
