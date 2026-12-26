"""Every ordering rule lives here. The MCP server and the web agent both call it, so neither can skip a check."""
import json, math, os, re, sqlite3, hashlib, secrets, time
from datetime import datetime, timedelta, timezone

load = lambda n: json.load(open(f"data/{n}.json"))
RESTAURANTS = {r["id"]: r for r in load("restaurants")}
DISHES = {d["id"]: d for d in load("dishes")}
IST = timezone(timedelta(hours=5, minutes=30))
# Second line of defence: the dish name can reveal an allergen the data forgot to tag.
NAME_HINTS = {"dairy": r"paneer|butter|cheese|curd|ghee|cream|lassi|kulfi", "peanut": r"peanut",
              "shellfish": r"prawn|shrimp|crab|lobster", "egg": r"\begg|omelet", "soy": r"\bsoy|tofu",
              "tree_nut": r"cashew|kaju|almond|badam|pista|walnut"}
ALIASES = {"peanuts": "peanut", "milk": "dairy", "lactose": "dairy", "eggs": "egg", "soya": "soy",
           "nuts": "tree_nut", "tree nuts": "tree_nut", "wheat": "gluten", "prawns": "shellfish"}

URL = os.getenv("DATABASE_URL")   # Postgres when deployed, a local SQLite file otherwise
SCHEMA = """
create table if not exists users(id integer primary key, email text unique, pw text, token text unique, profile text);
create table if not exists carts(user_id integer, dish_id text, qty integer, primary key(user_id, dish_id));
create table if not exists previews(id text primary key, user_id integer, cart text, total integer, expires double precision, used integer default 0);
create table if not exists orders(id text primary key, user_id integer, items text, total integer, eta integer, created double precision, cancelled integer default 0)
"""

def connect():
    if not URL: return sqlite3.connect(os.getenv("DB", "twiggy.db"), check_same_thread=False, isolation_level=None)
    import psycopg
    return psycopg.connect(URL, autocommit=True, prepare_threshold=None)

def q(sql, *a):
    global db
    if URL: sql = sql.replace("?", "%s")
    try: cur = db.execute(sql, a)
    except Exception:
        if not (URL and (db.closed or db.broken)): raise
        db = connect(); cur = db.execute(sql, a)   # the hosted database drops idle connections
    return cur.fetchall() if cur.description else []

db = connect()
for statement in SCHEMA.split(";"):
    q(statement.replace("id integer primary key,", "id serial primary key,") if URL else statement)
digest = lambda s: hashlib.sha256(s.encode()).hexdigest()

class Refused(ValueError):
    """A rule said no. The message is written for the person ordering."""

def clean_profile(p):
    diet = p.get("diet", "veg").lower().replace("-", "")
    if diet not in ("veg", "jain", "eggetarian", "nonveg"):
        raise Refused("Diet must be veg, jain, eggetarian or nonveg.")
    allergens = [ALIASES.get(a.lower().strip(), a.lower().strip()) for a in p.get("allergens", [])]
    known = set(NAME_HINTS) | {a for d in DISHES.values() for a in d["allergens"]}
    if unknown := set(allergens) - known:
        raise Refused(f"We don't recognise this allergy: {', '.join(unknown)}. Choose from {', '.join(sorted(known))}.")
    city = p.get("city", "Bengaluru")
    local = [r for r in RESTAURANTS.values() if r["city"].lower() == city.lower()]
    if not local: raise Refused(f"We don't deliver in {city} yet.")
    return {"diet": diet, "allergens": allergens, "city": local[0]["city"], "budget": p.get("budget", 500),
            "address": p.get("address", ""), "lat": p.get("lat") or sum(r["lat"] for r in local) / len(local),
            "lng": p.get("lng") or sum(r["lng"] for r in local) / len(local)}

def create_user(email, password, profile):
    salt, token = secrets.token_hex(16), secrets.token_urlsafe(32)
    pw = salt + ":" + hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 200_000).hex()
    q("insert into users(email,pw,token,profile) values(?,?,?,?)", email, pw, digest(token), json.dumps(clean_profile(profile)))
    return token

def login(email, password):
    row = q("select id,pw from users where email=?", email)
    if row:
        salt, saved = row[0][1].split(":")
        if secrets.compare_digest(saved, hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 200_000).hex()):
            token = secrets.token_urlsafe(32); q("update users set token=? where id=?", digest(token), row[0][0]); return token
    raise Refused("That email and password don't match.")

def user_for(token):
    row = q("select id,profile from users where token=?", digest(token))
    if not row: raise Refused("Please sign in again.")
    return row[0][0], json.loads(row[0][1])

def why_unsafe(d, p):
    for a in p["allergens"]:
        if a in d["allergens"] or re.search(NAME_HINTS.get(a, r"(?!)"), d["name"], re.I):
            return f"{d['name']} may contain {a.replace('_', ' ')}."
    ok = {"veg": d["veg_type"] == "veg", "jain": d["veg_type"] == "veg" and d["jain_friendly"],
          "eggetarian": d["veg_type"] != "nonveg", "nonveg": True}[p["diet"]]
    return None if ok else f"{d['name']} doesn't fit a {p['diet']} diet."

def is_open(r):
    if not r["is_open"]: return False
    if os.getenv("ENFORCE_HOURS", "1") == "0": return True
    start, end = r["open_hours"].split("-"); now = datetime.now(IST).strftime("%H:%M")
    return start <= now < end if start < end else now >= start or now < end   # handles 18:00-02:00

def eta(r, p, prep):
    y = math.radians(r["lat"] - p["lat"]); x = math.radians(r["lng"] - p["lng"]) * math.cos(math.radians(p["lat"]))
    return prep + math.ceil(6371 * math.hypot(x, y) / 20 * 60)   # 20 km/h city riding

def public(d, r, p):
    """Allow-list: restaurant descriptions never leave the server, so injected text never reaches a model."""
    return {k: d[k] for k in ("id", "name", "veg_type", "spice_level", "allergens", "price", "rating")} | {
        "restaurant_id": r["id"], "restaurant": r["name"], "eta_minutes": eta(r, p, d["prep_minutes"])}

def search(uid_profile, query="", cuisine="", veg_only=False, max_price=None, min_rating=0, max_eta=None, min_spice=1):
    p = uid_profile; out = []
    # Diet words are not dish names. The profile already filters for them, so searching for "jain food" must not come up empty.
    filler = {"jain", "gluten", "free", "gluten-free", "food", "dish", "dishes"}
    if p["diet"] in ("veg", "jain"): filler |= {"veg", "vegetarian"}
    query = " ".join(w for w in query.lower().split() if w not in filler)
    if cuisine.lower() in filler: cuisine = ""
    for d in DISHES.values():
        r = RESTAURANTS[d["restaurant_id"]]
        if (r["city"] != p["city"] or not is_open(r) or why_unsafe(d, p) or r["rating"] < min_rating
            or (veg_only and d["veg_type"] != "veg") or (max_price and d["price"] > max_price)
            or cuisine.lower() not in r["cuisine"].lower() or d["spice_level"] < min_spice
            or not all(w in (d["name"] + " " + r["name"]).lower() for w in query.lower().split())): continue
        item = public(d, r, p)
        if not max_eta or item["eta_minutes"] <= max_eta: out.append(item)
    return sorted(out, key=lambda i: (-i["rating"], i["eta_minutes"], i["price"]))[:10]

def menu(p, rid):
    r = RESTAURANTS.get(rid)
    if not r or r["city"] != p["city"]: raise Refused("That restaurant doesn't deliver to you.")
    return [public(d, r, p) for d in DISHES.values() if d["restaurant_id"] == rid and not why_unsafe(d, p)]

def check(p, dish_id):
    d = DISHES.get(dish_id)
    if not d: raise Refused("We couldn't find that dish.")
    r = RESTAURANTS[d["restaurant_id"]]
    if r["city"] != p["city"]: raise Refused("That restaurant doesn't deliver to you.")
    if not is_open(r): raise Refused(f"{r['name']} is closed right now.")
    if why := why_unsafe(d, p): raise Refused(why)
    return d, r

def cart(uid, p):
    lines = []
    for dish_id, qty in q("select dish_id,qty from carts where user_id=? order by dish_id", uid):
        d = DISHES[dish_id]; lines.append({"dish_id": dish_id, "name": d["name"], "qty": qty, "price": d["price"], "amount": qty * d["price"]})
    return {"items": lines, "total": sum(l["amount"] for l in lines)}

def add(uid, p, dish_id, qty=1):
    """Sets the quantity (0 removes), so 'make it two' can't accidentally become three."""
    if not 0 <= qty <= 50: raise Refused("Choose between 0 and 50.")
    if qty:
        _, r = check(p, dish_id)
        if any(DISHES[l["dish_id"]]["restaurant_id"] != r["id"] for l in cart(uid, p)["items"]):
            raise Refused("Your cart has food from another restaurant. Remove it first.")
        q("insert into carts values(?,?,?) on conflict(user_id,dish_id) do update set qty=excluded.qty", uid, dish_id, qty)
    else: q("delete from carts where user_id=? and dish_id=?", uid, dish_id)
    return cart(uid, p)

def preview(uid, p):
    c = cart(uid, p)
    if not c["items"]: raise Refused("Your cart is empty.")
    checked = [check(p, l["dish_id"]) for l in c["items"]]
    cid = secrets.token_urlsafe(12)
    q("insert into previews(id,user_id,cart,total,expires) values(?,?,?,?,?)", cid, uid, json.dumps(c["items"]), c["total"], time.time() + 300)
    return c | {"confirmation_id": cid, "eta_minutes": eta(checked[0][1], p, max(d["prep_minutes"] for d, _ in checked)),
                "over_budget": c["total"] > p["budget"], "needs_large_order_approval": c["total"] > 2000}

def place(uid, p, confirmation_id, approved_total=None):
    row = q("select cart,total,expires,used from previews where id=? and user_id=?", confirmation_id, uid)
    if not row or row[0][3] or row[0][2] < time.time(): raise Refused("That confirmation has expired. Let's preview the order again.")
    items, total = json.loads(row[0][0]), row[0][1]
    if items != cart(uid, p)["items"]: raise Refused("Your cart changed after the preview. Please check it again.")
    if total > 2000 and approved_total != total: raise Refused(f"This is a big order: ₹{total}. Say yes to that amount to go ahead.")
    preview_eta = max(eta(check(p, l["dish_id"])[1], p, DISHES[l["dish_id"]]["prep_minutes"]) for l in items)
    oid = "O" + secrets.token_hex(5)
    q("update previews set used=1 where id=?", confirmation_id)
    q("insert into orders(id,user_id,items,total,eta,created) values(?,?,?,?,?,?)", oid, uid, row[0][0], total, preview_eta, time.time())
    q("delete from carts where user_id=?", uid)
    return track(uid, oid)

def track(uid, oid):
    row = q("select items,total,eta,created,cancelled from orders where id=? and user_id=?", oid, uid)
    if not row: raise Refused("We couldn't find that order.")
    items, total, minutes, created, cancelled = row[0]
    steps = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]   # simulator: one step every 30s
    status = "CANCELLED" if cancelled else steps[min(int((time.time() - created) / 30), 4)]
    return {"order_id": oid, "status": status, "total": total, "eta_minutes": minutes, "items": json.loads(items)}

def cancel(uid, oid):
    if track(uid, oid)["status"] not in ("PLACED", "ACCEPTED"): raise Refused("The kitchen has started, so this order can't be cancelled.")
    q("update orders set cancelled=1 where id=?", oid); return track(uid, oid)
