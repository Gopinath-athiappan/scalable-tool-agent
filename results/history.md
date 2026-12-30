# What changed, and why

| Date | Measured at 500 tools, 30 questions | Result | What I changed next |
|---|---|---|---|
| 30 Dec 2026 | Right tool in top 5, meaning + exact words | 20/30 | Dropped exact words |
| 30 Dec 2026 | Right tool in top 5, meaning only | 28/30 | Kept |
| 31 Dec 2026 | LLM's first choice from the top 5 (`gemini-3.5-flash-lite`) | 13/30 | See below |
| 31 Dec 2026 | LLM's first choice from all 500 tools | 10/30, with about 20 times the tokens | |
| 31 Dec 2026 | After the changes below: same 30 questions, top 5 | 29/30 | These questions were used for tuning |
| 31 Dec 2026 | After the changes below: 20 fresh questions, top 5 | **15/20** | The fair score. Shown all 500 tools: 16/20, with about 22 times the tokens |

**Why only 13:** in most of the wrong answers, the LLM searched again for a tool it already had. When a detail such as an ID was missing, it avoided the right tool.

**Changes:**
- Required inputs of service tools are shown to the LLM as optional. Code still requires them and asks the user.
- After a repeated search, the LLM is told which matches it already has.
- The prompt says that a missing detail is never a reason to search again.
- The descriptions of two tools now use everyday words such as "sales".
- The score now allows a repeated search before the final choice, as in the real chat. Choices made at once are still shown separately.
- 20 fresh questions were added, because the first 30 were used to make these changes.

**What still goes wrong on the fresh questions (5 of 20):**
- Two times the LLM picked an accounting tool instead of the PayPal one, because the question did not name a service.
- Two times it picked no tool.
- Once the search did not find the right tool.

These were left as they are. Fixing them and testing on the same questions again would no longer be a fair test.
