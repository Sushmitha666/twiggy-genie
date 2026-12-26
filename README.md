# Twiggy Genie
Food ordering where your allergies and diet are rules, not suggestions.

**Try it:** https://twiggy-genie-17u7.onrender.com (free hosting: the first visit can take about a minute)

## What you can do
Sign up with your diet, allergies, city and budget. Ask in your own words. Genie finds a safe dish, shows the bill and waits for your yes.

## Also built
- **Live order tracking:** each stage appears in the chat (Server-Sent Events).
- **Voice ordering:** tap Speak in Chrome; Genie reads its reply aloud.
- **Hinglish:** ask in Hindi written in English letters.
- **Time-of-day greeting**, past orders and one-tap reorder.
  
## Get a test token
    curl -X POST https://twiggy-genie-17u7.onrender.com/api/eval/token -H 'content-type: application/json' -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'

MCP endpoint: `https://twiggy-genie-17u7.onrender.com/mcp` (Streamable HTTP), header `Authorization: Bearer <token>`.

## Run it yourself
    pip install -r requirements.txt
    GEMINI_API_KEY=your-key uvicorn server:app --port 8000

Settings: `DATABASE_URL` (Postgres; SQLite file if unset), `GEMINI_MODEL`, `ENFORCE_HOURS=0` to ignore opening hours. The live demo ignores opening hours so it can be tried at any time. Restaurants marked closed stay closed.

Tests: `pip install pytest && pytest`

## Eval results
30 of the 40 sample requests, run through the real agent and MCP server with `python eval.py` (model: gemini-3.5-flash-lite). Run it from the Actions tab.

| Run | Success | Violations | Tool calls | Median latency | Tokens per request |
|---|---|---|---|---|---|
| 1 | 25/30 | 0 | 3.0 | 2.5 s | 5550 |
| 2 (diet-word search fix) | 20/30 | 0 | 2.3 | 4.7 s | 4522 |
| 3 (prompt and check fix) | 27/30 | 0 | 2.6 | 6.9 s | 5136 |

Cost: ₹0 on the Gemini free tier.

**What changed.** Run 1 missed both “jain food, gluten free” requests although safe dishes existed; search now ignores diet words. In run 2 Genie often listed dishes without adding one, so the instructions now tell it to pick and show the bill. Run 2 also showed our check wrongly failing a correct clarifying question that had no question mark, so part of the gain comes from fixing the check.

**The three misses.** Genie could not find the dish or dessert asked for and offered something else instead of adding it. We count these as misses.

## Known limits
- Chat history is kept in memory, so a restart starts a fresh conversation. Accounts, carts and orders are stored.
- Outside MCP clients must get the user's yes themselves before calling `place_order`.
- The eval sends one message per request. It did not exercise the above-₹2,000 step; a unit test covers that rule.
