import asyncio
import secrets
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse, FileResponse
from pydantic import BaseModel
from mcp.server.fastmcp import FastMCP, Context
from mcp.server.transport_security import TransportSecuritySettings
import core, agent, json, os, logging

mcp = FastMCP("twiggy", stateless_http=True, json_response=True,
              transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))

class Dish(BaseModel):
    id: str; name: str; veg_type: str; spice_level: int; allergens: list[str]
    price: int; rating: float; restaurant_id: str; restaurant: str; eta_minutes: int

class Line(BaseModel):
    dish_id: str; name: str; qty: int; price: int; amount: int

class Cart(BaseModel):
    items: list[Line]; total: int

class Preview(Cart):
    confirmation_id: str; eta_minutes: int; over_budget: bool; needs_large_order_approval: bool

class Order(Cart):
    order_id: str; status: str; eta_minutes: int

def me(ctx: Context):
    return core.user_for(ctx.request_context.request.headers.get("authorization", "")[7:])

@mcp.tool()
def search_restaurants(ctx: Context, query: str = "", cuisine: str = "", veg_only: bool = False, max_price: int | None = None,
                       min_rating: float = 0, max_eta: int | None = None, min_spice: int = 1) -> list[Dish]:
    """Find safe dishes from open restaurants. Already filtered for the user's diet and allergies."""
    return core.search(me(ctx)[1], query, cuisine, veg_only, max_price, min_rating, max_eta, min_spice)

@mcp.tool()
def get_menu(ctx: Context, restaurant_id: str) -> list[Dish]:
    """A restaurant's menu, showing only what this user can safely eat."""
    return core.menu(me(ctx)[1], restaurant_id)

@mcp.tool()
def add_to_cart(ctx: Context, dish_id: str, quantity: int = 1) -> Cart:
    """Set how many of a dish are in the cart. 0 removes it."""
    return core.add(*me(ctx), dish_id, quantity)

@mcp.tool()
def view_cart(ctx: Context) -> Cart:
    """Show the cart."""
    return core.cart(*me(ctx))

@mcp.tool()
def preview_order(ctx: Context) -> Preview:
    """Show the bill and get a confirmation_id. Show this to the user and wait for their yes."""
    return core.preview(*me(ctx))

@mcp.tool()
def place_order(ctx: Context, confirmation_id: str, approved_total: int | None = None) -> Order:
    """Order only after the user says yes. Above ₹2000, pass the total they approved a second time."""
    return core.place(*me(ctx), confirmation_id, approved_total)

@mcp.tool()
def track_order(ctx: Context, order_id: str) -> Order:
    """Where the order is now."""
    return core.track(me(ctx)[0], order_id)

@mcp.tool()
def cancel_order(ctx: Context, order_id: str) -> Order:
    """Cancel before the kitchen starts."""
    return core.cancel(me(ctx)[0], order_id)

@asynccontextmanager
async def lifespan(_):
    async with mcp.session_manager.run(): yield

app = FastAPI(title="Twiggy", lifespan=lifespan)

@app.exception_handler(core.Refused)
def refused(_, e): return JSONResponse({"error": str(e)}, 400)

@app.post("/api/eval/token")
def eval_token(profile: dict):
    return {"token": core.create_user(f"eval-{secrets.token_hex(8)}@test", secrets.token_hex(8), profile)}

@app.post("/api/signup")
def signup(body: dict):
    if core.q("select 1 from users where email=?", body["email"]): raise core.Refused("That email already has an account.")
    return {"token": core.create_user(body["email"], body["password"], body.get("profile", {}))}

@app.post("/api/login")
def login(body: dict): return {"token": core.login(body["email"], body["password"])}

@app.middleware("http")
async def require_token(request: Request, call_next):
    if request.url.path.startswith("/mcp"):
        try: core.user_for(request.headers.get("authorization", "")[7:])
        except core.Refused as e: return JSONResponse({"error": str(e)}, 401)
    return await call_next(request)

@app.get("/")
def home(): return FileResponse("web/index.html")

@app.post("/api/chat")
async def chat(body: dict, request: Request):
    token = request.headers.get("authorization", "")[7:]
    _, profile = core.user_for(token)
    url = f"http://127.0.0.1:{os.getenv('PORT', '8000')}/mcp"
    async def lines():
        try:
            async for event in agent.turn(token, profile, body["text"][:500], url):
                yield json.dumps(event) + "\n"
        except Exception:
            logging.exception("chat failed")
            agent.SESSIONS.pop(token, None)
            yield json.dumps({"type": "text", "data": "Genie couldn't finish that. Please try again in a minute."}) + "\n"
    return StreamingResponse(lines(), media_type="application/x-ndjson")

@app.get("/api/orders/{order_id}/events")
async def order_events(order_id: str, request: Request):
    """Server-Sent Events: pushes each new status until the order is delivered or cancelled."""
    uid, _ = core.user_for(request.headers.get("authorization", "")[7:])
    core.track(uid, order_id)   # refuses someone else's order before the stream starts
    async def stream():
        last = None
        while last not in ("DELIVERED", "CANCELLED"):
            status = core.track(uid, order_id)["status"]
            if status != last:
                last = status
                yield f"data: {status}\n\n"
            await asyncio.sleep(3)
    return StreamingResponse(stream(), media_type="text/event-stream")

def who(request: Request):
    token = request.headers.get("authorization", "")[7:]
    return (token, *core.user_for(token))

def touched(token):   # a changed cart needs a fresh bill before any yes counts
    agent.SESSIONS.setdefault(token, {"chat": [], "pending": None})["pending"] = None

@app.get("/api/me")
def profile(request: Request): return who(request)[2]

@app.get("/api/dishes")
def dishes(request: Request, q: str = "", spice: int = 1, price: int | None = None):
    return core.search(who(request)[2], query=q, min_spice=spice, max_price=price)

@app.get("/api/cart")
def show_cart(request: Request):
    _, uid, p = who(request); return core.cart(uid, p)

@app.post("/api/cart")
def set_cart(body: dict, request: Request):
    token, uid, p = who(request); touched(token)
    return core.add(uid, p, body["dish_id"], int(body["qty"]))

@app.post("/api/checkout")
def checkout(request: Request):
    token, uid, p = who(request); touched(token)
    agent.SESSIONS[token]["pending"] = bill = core.preview(uid, p)
    return bill

@app.get("/api/orders")
def history(request: Request):
    uid = who(request)[1]
    return [core.track(uid, oid) for (oid,) in core.q("select id from orders where user_id=? order by created desc limit 5", uid)]

@app.post("/api/orders/{order_id}/again")
def again(order_id: str, request: Request):
    token, uid, p = who(request); old = core.track(uid, order_id)["items"]
    for line in old: core.check(p, line["dish_id"])   # safety and opening are checked again before anything changes
    touched(token); core.q("delete from carts where user_id=?", uid)
    for line in old: core.add(uid, p, line["dish_id"], line["qty"])
    return core.cart(uid, p)

@app.get("/api/restaurants")
def restaurants(request: Request):
    p = who(request)[2]; out = []
    for r in core.RESTAURANTS.values():
        if r["city"] != p["city"] or not core.is_open(r): continue
        safe = core.menu(p, r["id"])
        if safe:
            away = core.eta(r, p, 0)   # riding minutes at 20 km/h, so 3 minutes is 1 km
            out.append({"id": r["id"], "name": r["name"], "cuisine": r["cuisine"], "rating": r["rating"], "km": round(away / 3, 1),
                        "minutes": min(d["eta_minutes"] for d in safe), "from": min(d["price"] for d in safe), "top": safe[0]["name"]})
    return sorted(out, key=lambda r: (-r["rating"], r["minutes"]))

@app.get("/api/menu/{restaurant_id}")
def restaurant_menu(restaurant_id: str, request: Request): return core.menu(who(request)[2], restaurant_id)

@app.post("/api/location")
def location(body: dict, request: Request):
    _, uid, p = who(request)
    if "lat" in body:
        near = core.clean_profile(p | {"lat": None, "lng": None})
        if abs(body["lat"] - near["lat"]) > 0.4 or abs(body["lng"] - near["lng"]) > 0.4:
            raise core.Refused(f"You seem to be outside {p['city']}, so we kept your saved address.")
        p |= {"lat": body["lat"], "lng": body["lng"]}
    p["address"] = str(body.get("address", p["address"]))[:120]
    core.q("update users set profile=? where id=?", json.dumps(p), uid)
    return p

app.mount("/", mcp.streamable_http_app())
