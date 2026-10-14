"""Формы модуля IRZ."""

from flask_wtf import FlaskForm
from wtforms import MultipleFileField, SubmitField
from wtforms.validators import DataRequired


class IRZSchemeForm(FlaskForm):
    files = MultipleFileField("Схемы PDF", validators=[DataRequired(message="Выберите хотя бы один PDF")])
    submit = SubmitField("Загрузить")
