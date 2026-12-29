"""Carrello con sconto: prezzi in centesimi."""


def total(prices: list[int], discount_percent: int = 0) -> int:
    """Somma dei prezzi meno lo sconto percentuale, arrotondata al centesimo."""
    subtotal = sum(prices)
    discount = subtotal * discount_percent // 100
    return subtotal + discount
