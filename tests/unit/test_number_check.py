"""U6: the number check."""

import pytest

from app.agent.number_check import Value, unsupported, unsupported_plain, values_in

TOOL = '{"output": {"date": "Monday, 14 December 2026", "time": "21:05", "time_12h": "9:05 PM"}}'


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("It's 9:05 pm now", [Value("time", "9:05", "9:05 pm")]),
        ("It's 21:05", [Value("time", "9:05", "21:05")]),
        ("Meet at 7 PM", [Value("time", "7:00", "7 PM")]),
        ("Hu 9.30 am e aavish", [Value("time", "9:30", "9.30 am")]),
        ("અત્યારે ૯:૦૫ થયા", [Value("time", "9:05", "9:05")]),
        ("अभी ९:०५ बजे हैं", [Value("time", "9:05", "9:05")]),
        ("It costs ₹1,500", [Value("amount", "1500", "₹1,500")]),
        ("Rs. 250.00 only", [Value("amount", "250", "Rs. 250.00")]),
        ("200 rupees", [Value("amount", "200", "200 rupees")]),
        ("૫૦૦ રૂપિયા આપ્યા", [Value("amount", "500", "500 રૂપિયા")]),
        ("Fact #42 is gone", [Value("id", "42", "#42")]),
        ("order 123456 shipped", [Value("id", "123456", "123456")]),
        ("I have 2 cats and 14 December is Monday", []),
        ("Year 2026 was good", []),
    ],
)
def test_times_amounts_and_ids_are_found(text: str, found: list[Value]) -> None:
    assert values_in(text) == found


def test_a_value_from_a_tool_or_the_user_is_fine() -> None:
    assert unsupported("It's 9:05 PM, Monday.", [TOOL]) == []
    assert unsupported("It's 21:05 now", [TOOL]) == []  # the same time on a 24-hour clock
    assert unsupported("Your ₹1,500 bill is noted", ["mara 1500 rupiya baaki che"]) == []


def test_a_value_from_nowhere_is_caught() -> None:
    wrong = unsupported("It's 9:15 PM, and that's ₹300.", [TOOL])
    assert [(v.kind, v.key) for v in wrong] == [("time", "9:15"), ("amount", "300")]


def test_digits_of_any_script_compare_equal() -> None:
    assert unsupported("હવે ૯:૦૫ થયા છે", [TOOL]) == []
    assert unsupported("अभी ९:१५ बजे हैं", [TOOL]) == [Value("time", "9:15", "9:15")]


# -- web answers: every figure is a claim (Phase 5) ---------------------------------------

WEB = (
    '{"sources": [{"facts": ["Pune is 23°C, high 34°C.", "USD is 92.733 INR.", '
    '"Diesel is 95.36 per litre."]}]}'
)


def test_plain_figures_from_the_sources_pass() -> None:
    assert unsupported_plain("It is 23°C in Pune, up to 34°C.", [WEB]) == []
    assert unsupported_plain("૨૩ ડિગ્રી અને 34 ડિગ્રી", [WEB]) == []


def test_a_figure_from_nowhere_is_caught_without_a_currency_word() -> None:
    wrong = unsupported_plain("Diesel is 87.97 rupaye, and Pune is 21°C.", [WEB])
    assert [v.key for v in wrong] == ["87.97", "21"]


def test_a_rounded_figure_is_not_made_up() -> None:
    assert unsupported_plain("One dollar is 92.73 rupees.", [WEB]) == []
    assert [v.key for v in unsupported_plain("One dollar is 92.5 rupees.", [WEB])] == ["92.5"]


def test_links_times_and_single_digits_are_left_out() -> None:
    reply = "Top 3 results at 11:36 here: https://x.example/weather/3360?id=77123 and 2 more."
    assert unsupported_plain(reply, [WEB]) == []


def test_figures_already_reported_are_not_reported_twice() -> None:
    wrong = unsupported("It is ₹300 now", [WEB])
    assert unsupported_plain("It is ₹300 now", [WEB], skip=wrong) == []
