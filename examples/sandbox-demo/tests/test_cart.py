from cart import total


def test_no_discount() -> None:
    assert total([1000, 250]) == 1250


def test_discount() -> None:
    assert total([1000, 1000], 10) == 1800
