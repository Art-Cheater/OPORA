"""Утилиты для форм и AJAX-ответов с ошибками валидации."""

from __future__ import annotations

from flask_wtf import FlaskForm


_KNOWN_ERRORS = {
    "This field is required.": "заполните поле",
    "Not a valid choice.": "выберите значение из списка",
    "Not a valid date value.": "нужна дата в формате ГГГГ-ММ-ДД",
    "Not a valid time value.": "нужно время в формате ЧЧ:ММ",
    "Not a valid datetime value.": "нужны дата и время",
    "Invalid input.": "некорректное значение",
}


def humanize_form_error(error: str) -> str:
    """Переводит стандартные сообщения WTForms на понятный русский."""
    text = str(error).strip()
    if text in _KNOWN_ERRORS:
        return _KNOWN_ERRORS[text]
    if text.startswith("Field must be between"):
        return "проверьте длину текста"
    if text.startswith("Field cannot be longer than"):
        return "слишком длинное значение"
    return text


def form_errors_message(form: FlaskForm) -> str:
    """Человекочитаемое сообщение по ошибкам WTForms."""
    parts: list[str] = []
    for field_name, errors in list(form.errors.items()):
        texts = [humanize_form_error(item) for item in errors]
        field = getattr(form, field_name, None)
        if field is not None and hasattr(field, "errors"):
            field.errors = texts
        if field_name == "csrf_token":
            continue
        label = field.label.text if field is not None and hasattr(field, "label") else field_name
        for error in texts:
            parts.append(f"{label}: {error}")
    if parts:
        return "Не сохранено. " + "; ".join(parts)
    if "csrf_token" in form.errors:
        return "Сессия формы устарела. Обновите страницу и сохраните ещё раз."
    return "Не сохранено: проверьте заполнение полей."


def form_errors_dict(form: FlaskForm) -> dict[str, list[str]]:
    """Словарь ошибок полей для JSON-ответа."""
    return {k: list(v) for k, v in form.errors.items() if k != "csrf_token"}
