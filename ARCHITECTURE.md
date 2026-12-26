# How it fits together

    Web page (web/index.html)
        -> /api/chat (server.py)
            -> Genie (agent.py) <-> Gemini
                -> MCP tools at /mcp  <- Claude, Cursor, MCP Inspector
                    -> rules (core.py) -> Postgres + restaurant data

## One place for rules
`core.py` holds every rule. Genie and outside assistants use the same MCP tools, so neither can skip one.

## Decisions
**The confirmation id lives in code.** A prompt can be talked around. An id issued by `preview_order` cannot be guessed. It belongs to one user, lasts five minutes, works once and is rejected if the cart changed.

**Genie cannot place orders.** The model is never given `place_order`. The server calls it only when the person says yes. Above ₹2,000 it asks twice.

**Restaurant descriptions never reach the model.** Tool results contain only listed fields, so instructions hidden in descriptions have no route in.

**Allergens are checked twice.** Against the dish's tags, and against its name (paneer means dairy). Unknown allergy words are refused at signup rather than silently ignored.

**Set, don't add.** `add_to_cart` sets a quantity, so “make it two” cannot become three.

## Ask or act
Genie asks one question when the request is too vague or the named dish is unavailable. Otherwise it picks a safe match and shows the bill, because nothing is ordered without a yes.

## Simplifications
Delivery time is preparation time plus straight-line distance at 20 km/h. Order status moves one step every 30 seconds.
