# Twiggy Genie
Food ordering where your allergies and diet are rules, not suggestions.

    pip install -r requirements.txt
    uvicorn server:app --port 8000

Get a test token:

    curl -X POST localhost:8000/api/eval/token -H 'content-type: application/json' -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'

Connect MCP Inspector (`npx @modelcontextprotocol/inspector`) to `http://localhost:8000/mcp` with the header `Authorization: Bearer <token>`.

Set `ENFORCE_HOURS=0` to try ordering outside restaurant opening hours. Closed restaurants (`is_open: false`) stay closed.
