"""Пресеты фона чата."""

CHAT_BACKGROUNDS = {
    "default": "Стандарт",
    "dots": "Точки",
    "grid": "Сетка",
    "paper": "Бумага",
    "mint": "Мята",
    "sky": "Небо",
    "sand": "Песок",
    "night": "Ночь",
}


def background_choices() -> list[dict]:
    return [{"id": key, "label": label} for key, label in CHAT_BACKGROUNDS.items()]
