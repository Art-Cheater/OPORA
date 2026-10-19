"""Формы модуля отчётов."""

from __future__ import annotations

from flask_wtf import FlaskForm
from wtforms import DateField, SelectField, SubmitField
from wtforms.validators import Optional


class RequestsReportForm(FlaskForm):
    period = SelectField(
        "Период",
        choices=[
            ("week", "Прошедшая неделя"),
            ("month", "Прошедший месяц"),
            ("custom", "Свой период"),
        ],
        default="week",
    )
    date_from = DateField("С", validators=[Optional()], format="%Y-%m-%d")
    date_to = DateField("По", validators=[Optional()], format="%Y-%m-%d")
    submit = SubmitField("Показать")


class ObjectsReportForm(RequestsReportForm):
    """Тот же период, отдельный класс для шаблона отчёта по объектам."""


class TaskWorkReportForm(FlaskForm):
    assignee_id = SelectField("Сотрудник", choices=[], validators=[Optional()], validate_choice=False)
    source = SelectField(
        "Тип задачи",
        choices=[
            ("", "Все типы"),
            ("director", "Постановка"),
            ("defect", "Дефект"),
        ],
        validators=[Optional()],
    )
    status = SelectField(
        "Статус",
        choices=[
            ("", "Все статусы"),
            ("assigned", "Отправлена"),
            ("viewed", "Просмотрено"),
            ("in_progress", "В работе"),
            ("done", "Выполнена"),
            ("cancelled", "Отменена"),
        ],
        validators=[Optional()],
    )
    period = SelectField(
        "Период",
        choices=[
            ("all", "Всё время"),
            ("week", "Прошедшая неделя"),
            ("month", "Прошедший месяц"),
            ("custom", "Свой период"),
        ],
        default="all",
    )
    date_from = DateField("С", validators=[Optional()], format="%Y-%m-%d")
    date_to = DateField("По", validators=[Optional()], format="%Y-%m-%d")
    submit = SubmitField("Показать")
