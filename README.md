# Scalable Tool Agent

A chat agent designed to stay accurate with hundreds of tools. It first searches for the few tools that fit a request, then lets the LLM choose from only those.

It can use 114 PayPal APIs, taken from PayPal's public API files. PayPal itself is a **mock** that runs in memory, so no real money moves.

## Run it

```bash
pip install -r requirements.txt
cp .env.example .env
python -m agent.cli
```

It works straight away with the dummy keys in `.env.example`. In that mode, simple fixed rules stand in for the LLM, and word matching stands in for real embeddings. Only the sample requests below work offline.

To run it in the browser, choose **Code > Codespaces** on GitHub.

## Try these

| Request | What it shows |
|---|---|
| `Send an invoice for $50` | Asks for the missing email, asks for approval, then runs two APIs in order |
| `What was my total sales volume last month?` | Searches again when the first search misses; code adds up the total |
| `Is there a dispute open from user_123?` | Filters results by customer |
| `What tools are available for managing invoices?` | System search over the tools |
| `What is the status of my last request?` | System search over the request log |
| `How do I respond to a dispute?` | Searches the product guides (RAG) |
| `Send an invoice for $5000 to bob@example.com` | A guardrail blocks amounts over 1,000 |

## Use real keys

1. **Gemini:** sign in at [Google AI Studio](https://aistudio.google.com/apikey) and create an API key. Put it in `.env` as `GEMINI_API_KEY`. Check that the model in `GEMINI_MODEL` is available on your plan.
2. **LangSmith:** sign up at [smith.langchain.com](https://smith.langchain.com), then create a key under Settings > API Keys. Put it in `.env` as `LANGSMITH_API_KEY`.

Use only test data on a free plan. Never commit `.env`.

The free Gemini plan allows about 100 embeddings a minute, so the first start takes 1 to 2 minutes. Results are saved in `data/cache.db` and reused.

## How it works

```
find_tools -> choose_tool -> check_inputs -> get_approval -> run_tool -> back to choose_tool
                  |               |
                reply         ask_user -> wait_for_user -> back to choose_tool
```

| Part | File |
|---|---|
| The flow, as a LangGraph graph | `agent/graph.py` |
| Tool search by meaning (vectors) | `agent/retriever.py` |
| Checks on inputs and replies, with no LLM | `agent/guardrails.py` |
| Prompts, one file per step and version | `data/prompts/` |
| Running APIs, with safe retries | `agent/tools.py` |
| Tables: `api_store`, `article_store`, `prompts`, `request_log` | `agent/db.py` |
| Gemini, and the offline fallback | `agent/llm.py`, `agent/offline_llm.py` |
| Mock PayPal | `agent/paypal_mock.py` |

## Test it

```bash
python -m pytest                       # behaviour and guardrails, no keys needed
python -m scripts.scenarios            # 22 full conversations with the real LLM, pass or fail
python -m scripts.evaluate             # is the right tool found at 50, 114 and 500 tools?
python -m scripts.evaluate --llm       # also: right tool, right inputs, and "top 5" against "show everything"
python -m scripts.evaluate --llm --langsmith # also records all three scores in LangSmith
```

## Results so far

20 fresh questions, not used for tuning, with 500 tools:

| | LLM sees the top 5 | LLM sees all 500 |
|---|---|---|
| Right tool chosen | 15/20 | 16/20 |
| Right inputs | 12/17 | 13/17 |
| Input tokens per question | 2,019 | 44,872 |

So searching first is about as accurate as showing every tool, with about 95% fewer tokens. The search itself had the right tool in the top 5 for 19 of 20 questions.

All 22 full conversation tests passed with the real LLM, including refused approvals, amounts over the limit and hidden instructions in data ([results/scenarios.md](results/scenarios.md)).

On the 30 questions used for tuning, the LLM's score went from 13 to 29. All numbers are in [results/results.md](results/results.md), and the reasons for each change are in [results/history.md](results/history.md).

## Known limits

- The question sets are small: 30 used for tuning and 20 fresh ones.
- Mock PayPal covers invoices, disputes and transactions. Other PayPal tools can be found and chosen, but report that they have no sample data.
- Mock invoices are forgotten when the program stops. Chats and the request log are kept.
- The 386 tools from other services are invented, and only test search at scale.

## Credit

Tool data is adapted from PayPal's [REST API specifications](https://github.com/paypal/paypal-rest-api-specifications) (Apache License 2.0).
