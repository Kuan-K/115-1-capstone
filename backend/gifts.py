from dataclasses import dataclass


@dataclass(frozen=True)
class Gift:
    id: int
    name: str
    icon: str
    display_price: int


GIFT_CATALOG = (
    Gift(1, "Like", "👍", 10),
    Gift(2, "Rose", "🌹", 50),
    Gift(3, "Sports Car", "🏎️", 100),
    Gift(4, "Airplane", "✈️", 500),
    Gift(5, "Diamond", "💎", 666),
    Gift(6, "Yacht", "🛥️", 1000),
    Gift(7, "Ferris Wheel", "🎡", 2000),
    Gift(8, "Carousel", "🎠", 5000),
    Gift(9, "Castle", "🏰", 8888),
    Gift(10, "Rocket", "🚀", 16888),
)

GIFTS_BY_ID = {gift.id: gift for gift in GIFT_CATALOG}
