"""Формы проектов сторонних организаций."""

from flask_wtf import FlaskForm
from wtforms import SelectField, StringField, SubmitField, TextAreaField
from wtforms.validators import DataRequired, Length, Optional


class ExternalProjectFilterForm(FlaskForm):
    q = StringField("Поиск", validators=[Optional(), Length(max=255)])


class ExternalProjectForm(FlaskForm):
    name = TextAreaField(
        "Наименование проекта",
        validators=[DataRequired(message="Укажите наименование проекта."), Length(max=4000)],
    )
    organization_name = TextAreaField(
        "Организация, которая делает проект",
        validators=[DataRequired(message="Укажите организацию."), Length(max=2000)],
    )
    work_type = TextAreaField(
        "Вид работы",
        validators=[DataRequired(message="Укажите вид работы."), Length(max=2000)],
    )
    contractor_id = SelectField(
        "Подрядчик",
        choices=[],
        validate_choice=False,
        validators=[Optional()],
    )
    submit = SubmitField("Сохранить")
