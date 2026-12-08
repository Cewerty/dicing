import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from lark.exceptions import LarkError

from dicing import (
    DiceInvalidAmountError,
    DiceInvalidSidesError,
    DiceLimitError,
    SeededRandomStrategy,
    parse_dice_notation,
)
from dicing.utils.parser import dice_parser

from .support import DROP_CODES, KEEP_CODES, Expr, MaxRandom, MinRandom, expressions

# Regressions of bugs found in the old parser, checked by every property below.
REGRESSIONS = [
    Expr("d20", 1, 0, 1, 20, 1, 20),  # used to return a raw lark Tree
    Expr("d20+5-2", 1, 3, 4, 23, 4, 23),  # used to lose the d20
    Expr("4d6kh3+1d4", 2, 0, 4, 22, 4, 22),  # used to lose the d4
    Expr("1d20-1d4", 2, 0, 0, 16, -3, 19),  # dice subtraction used to raise
    Expr("2d20kh", 1, 0, 1, 20, 1, 20),  # amount omitted used to raise TypeError
]


def with_regressions(test):  # type: ignore[no-untyped-def]
    for expr in REGRESSIONS:
        test = example(expr)(test)
    return test


@with_regressions
@given(expressions())
def test_structure_matches_notation(expr: Expr) -> None:
    parsed = parse_dice_notation(expr.text)
    assert len(parsed.groups) == expr.groups
    assert parsed.modifier == expr.modifier


@with_regressions
@given(expressions())
def test_deterministic_strategies_give_exact_totals(expr: Expr) -> None:
    assert parse_dice_notation(expr.text, MinRandom()).roll() == expr.at_min
    assert parse_dice_notation(expr.text, MaxRandom()).roll() == expr.at_max


@with_regressions
@given(expressions())
def test_random_roll_within_bounds(expr: Expr) -> None:
    assert expr.low <= parse_dice_notation(expr.text).roll() <= expr.high


@given(st.integers(1, 20), st.integers(2, 100), st.sampled_from(KEEP_CODES + DROP_CODES), st.integers(1, 5))
def test_keep_drop_more_than_available_raises(count: int, sides: int, code: str, extra: int) -> None:
    with pytest.raises(DiceInvalidAmountError):
        parse_dice_notation(f"{count}d{sides}{code}{count + extra}")


@given(st.integers(2, 100))
def test_zero_dice_raises(sides: int) -> None:
    with pytest.raises(ValueError, match="positive"):
        parse_dice_notation(f"0d{sides}")


@given(st.integers(1, 20), st.sampled_from([0, 1]))
def test_dice_with_less_than_two_sides_raises(count: int, sides: int) -> None:
    with pytest.raises(DiceInvalidSidesError):
        parse_dice_notation(f"{count}d{sides}")


@given(st.text(st.characters(exclude_characters="0123456789dkhl+- \t\n\r\f"), min_size=1))
def test_garbage_raises_lark_error(text: str) -> None:
    with pytest.raises(LarkError):
        parse_dice_notation(text)


@pytest.mark.parametrize("text", ["", "2d6+", "+3", "d", "2d", "4d6kh3kk", "1d20--1"])
def test_malformed_notation_raises_lark_error(text: str) -> None:
    with pytest.raises(LarkError):
        parse_dice_notation(text)


def test_parsed_roll_is_lazy() -> None:
    parsed = parse_dice_notation("100d100")
    assert len({parsed.roll() for _ in range(20)}) > 1


@pytest.mark.parametrize(
    ("limit", "maximum", "at_limit", "over_limit"),
    [
        ("max_dice_per_group", 100, "100d6kl1", "101d6kl1"),
        ("max_total_dice", 200, "100d6dl100-100d6", "100d6dl100-100d6+d6"),
        ("max_sides", 1_000, "d1000", "d1001"),
        ("max_groups", 20, "+".join(["d6"] * 20 + ["1"]), "+".join(["d6"] * 21)),
        ("max_modifier_abs", 1_000_000, "d6-1000000", "d6-1000001"),
    ],
)
def test_parser_limit_boundaries(limit: str, maximum: int, at_limit: str, over_limit: str) -> None:
    parse_dice_notation(at_limit)
    with pytest.raises(DiceLimitError) as error:
        parse_dice_notation(over_limit)
    assert (error.value.limit, error.value.actual, error.value.maximum) == (limit, maximum + 1, maximum)
    parse_dice_notation(over_limit, None, **{limit: maximum + 1})
    parse_dice_notation(at_limit)


def test_count_limit_is_checked_before_creating_dice(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_if_called(*args: object, **kwargs: object) -> None:
        raise AssertionError("The parser called create_dice before checking the dice count")

    monkeypatch.setattr(dice_parser, "create_dice", fail_if_called)
    with pytest.raises(DiceLimitError) as error:
        parse_dice_notation("1000000000d6")
    assert error.value.limit == "max_dice_per_group"
    assert error.value.actual == 1_000_000_000
    assert isinstance(error.value, ValueError)


@pytest.mark.parametrize("notation", ["11-11", "6+5", "0-6-5"])
def test_modifier_limit_applies_to_terms_and_signed_sum(notation: str) -> None:
    with pytest.raises(DiceLimitError) as error:
        parse_dice_notation(notation, max_modifier_abs=10)
    assert (error.value.limit, error.value.actual, error.value.maximum) == ("max_modifier_abs", 11, 10)


def test_modifier_limit_allows_a_temporary_excess() -> None:
    assert parse_dice_notation("6+5-1", max_modifier_abs=10).modifier == 10


def test_zero_group_limit_allows_modifier_only() -> None:
    assert parse_dice_notation("1", max_groups=0).modifier == 1
    with pytest.raises(DiceLimitError, match="max_groups"):
        parse_dice_notation("d6", max_groups=0)


def test_invalid_limit_configuration() -> None:
    with pytest.raises(ValueError, match="max_total_dice"):
        parse_dice_notation("d6", max_total_dice=-1)
    with pytest.raises(TypeError, match="max_sides"):
        parse_dice_notation("d6", max_sides=True)


@given(expressions(), st.integers(0, 2**32))
def test_roll_detailed_breakdown_is_consistent(expr: Expr, seed: int) -> None:
    """Every die is either kept or dropped, and the detailed total equals ``roll()`` with the same seed."""
    parsed = parse_dice_notation(expr.text, SeededRandomStrategy(seed))
    result = parsed.roll_detailed()
    assert result.total == parse_dice_notation(expr.text, SeededRandomStrategy(seed)).roll()
    for group, group_result in zip(parsed.groups, result.groups, strict=True):
        assert len(group_result.rolls) == len(group.pool)
        assert sorted(group_result.kept + group_result.dropped) == sorted(group_result.rolls)
        assert group_result.sign == group.sign


@given(expressions())
def test_roll_detailed_with_max_random_shows_biggest_sides(expr: Expr) -> None:
    """With a loaded strategy every recorded roll is the biggest side of its die."""
    parsed = parse_dice_notation(expr.text, MaxRandom())
    for group, group_result in zip(parsed.groups, parsed.roll_detailed().groups, strict=True):
        assert group_result.rolls == tuple(die.biggest_side for die in group.pool)
