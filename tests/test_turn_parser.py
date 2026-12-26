"""One test per phrase that used to be misread. The parser is the safety net for the LLM as well."""

from __future__ import annotations

import pytest

from backend.app.turn_parser import parse_allergy_answer, parse_turn_keywords

WAITING = "awaiting_confirm"


@pytest.mark.parametrize(
    "text, expected",
    [
        ("I have a peanut allergy", {"peanut"}),
        ("I'm allergic to sesame", {"sesame"}),
        ("no fish", {"fish"}),
        ("I can't eat eggs", {"egg"}),
        ("I can’t eat eggs", {"egg"}),
        ("allergic to peanuts and dairy", {"peanut", "dairy"}),
        ("no peanuts, dairy or gluten", {"peanut", "dairy", "gluten"}),
        ("peanut-free noodles", {"peanut"}),
        ("bina moongphali ke noodles", {"peanut"}),
        ("mujhe moongphali se allergy hai", {"peanut"}),
        ("eggless brownie", {"egg"}),
        ("no nuts", {"tree_nuts", "peanut"}),
        ("noodles, no peanuts and egg fried rice", {"peanut"}),
        ("I'm not allergic to peanuts, get noodles", set()),
        ("no allergies, order dosa", set()),
        ("egg fried rice please", set()),
    ],
)
def test_allergy_phrases(text, expected):
    assert set(parse_turn_keywords(text, "browse").extra_allergens) == expected


@pytest.mark.parametrize("text, named", [("allergic to kiwi", ["kiwi"]), ("I have allergies", [""])])
def test_unknown_allergy_is_asked_about(text, named):
    turn = parse_turn_keywords(text, "browse")
    assert turn.intent == "ask_allergy"
    assert turn.unknown_allergens == named


def test_bare_answer_to_the_allergy_question():
    assert parse_allergy_answer("peanuts").extra_allergens == ["peanut"]
    assert set(parse_allergy_answer("yes, milk and eggs please").extra_allergens) == {"dairy", "egg"}
    assert parse_allergy_answer("order veg noodles") is None


@pytest.mark.parametrize(
    "text",
    ["yes", "Yes!", "yes please", "yeah go for it", "ok great, place the order", "sounds good", "haan ji", "theek hai", "confirm"],
)
def test_plain_yes_confirms(text):
    assert parse_turn_keywords(text, WAITING).intent == "confirm"


@pytest.mark.parametrize(
    "text",
    [
        "yes but no peanuts", "yes, make it two", "yes add a brownie too", "yes?", "ok wait", "ha ha", "hmm",
        "yes but swap the noodles", "ok but cheaper", "yes, under 200", "don't place the order", "yes no", "not yes",
    ],
)
def test_anything_more_than_yes_does_not_confirm(text):
    assert parse_turn_keywords(text, WAITING).intent != "confirm"


@pytest.mark.parametrize(
    "text, price, minutes",
    [
        ("pizza under 30 minutes", None, 30),
        ("pizza under 30 mins", None, 30),
        ("biryani within 45 min under 300", 30000, 45),
        ("noodles under ₹1,200", 120000, None),
        ("something veg in half an hour", None, 30),
        ("300 ke andar kuch teekha", 30000, None),
    ],
)
def test_time_is_not_money(text, price, minutes):
    turn = parse_turn_keywords(text, "browse")
    assert (turn.max_price_paise, turn.max_eta_min) == (price, minutes)


@pytest.mark.parametrize(
    "text, qty",
    [
        ("Get me two dosas", 2), ("order 3 veg hakka noodles", 3), ("do plate masala dosa bhej do", 2),
        ("masala dosa bhej do", None), ("do you have dosa", None), ("dosa under 300", None),
    ],
)
def test_quantities(text, qty):
    assert parse_turn_keywords(text, "browse").qty == qty


@pytest.mark.parametrize(
    "text, intent",
    [
        ("add egg fried rice", "edit_add"), ("one more", "edit_qty"), ("remove the noodles", "edit_remove"),
        ("swap it", "edit_swap"), ("something less spicy", "edit_swap"), ("order pani puri", "new_request"),
    ],
)
def test_cart_edits(text, intent):
    assert parse_turn_keywords(text, WAITING).intent == intent


def test_spicy_uses_the_0_to_5_scale():
    assert parse_turn_keywords("something spicy", "browse").min_spice == 3
    assert parse_turn_keywords("I can't eat spicy food", "browse").min_spice is None
