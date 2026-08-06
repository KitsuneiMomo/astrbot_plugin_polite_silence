from main import resolve_trigger_percent


def test_group_uses_global_percent():
    assert resolve_trigger_percent({"trigger_percent": 30}, False) == 30


def test_private_follows_global_when_unset():
    assert resolve_trigger_percent({"trigger_percent": 30}, True) == 30
    assert (
        resolve_trigger_percent(
            {"trigger_percent": 30, "trigger_percent_private": -1},
            True,
        )
        == 30
    )


def test_private_uses_independent_percent():
    assert (
        resolve_trigger_percent(
            {"trigger_percent": 30, "trigger_percent_private": 0},
            True,
        )
        == 0
    )
    assert (
        resolve_trigger_percent(
            {"trigger_percent": 30, "trigger_percent_private": 50},
            True,
        )
        == 50
    )


def test_private_percent_does_not_affect_group():
    assert (
        resolve_trigger_percent(
            {"trigger_percent": 30, "trigger_percent_private": 0},
            False,
        )
        == 30
    )


def test_values_are_clamped_to_valid_range():
    assert (
        resolve_trigger_percent(
            {"trigger_percent": 150, "trigger_percent_private": -5},
            True,
        )
        == 0
    )
    assert (
        resolve_trigger_percent(
            {"trigger_percent": 150, "trigger_percent_private": 200},
            True,
        )
        == 100
    )
