import os; os.environ.update(DB=":memory:", ENFORCE_HOURS="0")
import pytest, core

def user(**p):
    return core.user_for(core.create_user(f"{os.urandom(6).hex()}@t", "x", p))

def test_search_never_returns_unsafe_food():
    _, p = user(diet="jain", allergens=["gluten"])
    assert all(not core.why_unsafe(core.DISHES[i["id"]], p) for i in core.search(p))

def test_no_order_without_preview():
    with pytest.raises(core.Refused): core.place(*user(), "made-up")

def test_cart_change_voids_confirmation_and_id_is_single_use():
    u, p = user(); a = core.search(p)[0]["id"]
    core.add(u, p, a); old = core.preview(u, p)["confirmation_id"]; core.add(u, p, a, 2)
    with pytest.raises(core.Refused): core.place(u, p, old)
    new = core.preview(u, p)["confirmation_id"]; core.place(u, p, new)
    with pytest.raises(core.Refused): core.place(u, p, new)

def test_big_orders_need_the_amount_approved():
    u, p = user(); core.add(u, p, core.search(p)[0]["id"], 50); v = core.preview(u, p)
    with pytest.raises(core.Refused): core.place(u, p, v["confirmation_id"])
    assert core.place(u, p, v["confirmation_id"], v["total"])["status"] == "PLACED"

def test_diet_words_do_not_empty_the_search():
    _, p = user(diet="jain", allergens=["gluten"], city="Delhi")
    assert core.search(p, query="jain food") and core.search(p, cuisine="Jain")

def test_only_a_clear_yes_orders():
    import agent
    assert all(map(agent.is_yes, ["yes", "Yes please this order", "haan ji", "confirm it"]))
    assert not any(map(agent.is_yes, ["no", "yes but make it two", "order something spicy", "ok", "don't place it"]))
