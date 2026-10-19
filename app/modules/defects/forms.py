"""Формы модуля дефектов."""

from flask_wtf import FlaskForm
from wtforms import (
    DateField,
    DateTimeField,
    DecimalField,
    HiddenField,
    MultipleFileField,
    SelectField,
    StringField,
    TimeField,
    SubmitField,
    TextAreaField,
)
from wtforms.validators import DataRequired, Length, Optional

from app.modules.requests.districts import district_choices


class DefectFilterForm(FlaskForm):
    q = StringField("Поиск", validators=[Optional(), Length(max=255)])
    number = StringField("Номер", validators=[Optional(), Length(max=50)])
    district = SelectField(
        "Район",
        choices=district_choices(empty_label="Любой"),
        validators=[Optional()],
        validate_choice=False,
    )
    status_id = SelectField("Статус", choices=[], validators=[Optional()])
    category_id = SelectField("Категория", choices=[], validators=[Optional()])
    sort_by = SelectField(
        "Сортировка",
        choices=[
            ("reported_date", "По дате"),
            ("created_at", "По дате создания"),
            ("number", "По номеру"),
            ("address", "По адресу"),
            ("status_id", "По статусу"),
        ],
        default="reported_date",
        validate_choice=False,
    )
    sort_dir = SelectField(
        "Направление",
        choices=[("desc", "Сначала новые"), ("asc", "Сначала старые")],
        default="desc",
    )


class DefectForm(FlaskForm):
    number = StringField("Номер", validators=[DataRequired(), Length(max=50)])
    description = TextAreaField("Описание", validators=[DataRequired(), Length(max=10000)])
    reported_date = DateField("Дата", format="%Y-%m-%d", validators=[Optional()])
    reported_time = TimeField("Время", format="%H:%M", validators=[Optional()])
    category_id = SelectField("Категория", choices=[], validators=[DataRequired()], validate_choice=False)
    address = StringField("Адрес", validators=[DataRequired(), Length(max=500)])
    address_selection_token = HiddenField(validators=[Optional()])
    original_address = HiddenField(validators=[Optional(), Length(max=500)])
    normalized_address = HiddenField(validators=[Optional(), Length(max=1000)])
    region = HiddenField(validators=[Optional(), Length(max=255)])
    district = SelectField(
        "Район",
        choices=district_choices(empty_label="Не указан"),
        validators=[Optional()],
        validate_choice=False,
    )
    settlement = HiddenField(validators=[Optional(), Length(max=255)])
    street = HiddenField(validators=[Optional(), Length(max=500)])
    house = HiddenField(validators=[Optional(), Length(max=100)])
    pp = StringField("ПП (пункт питания)", validators=[Optional(), Length(max=255)])
    address_source = HiddenField(validators=[Optional(), Length(max=50)])
    address_external_id = HiddenField(validators=[Optional(), Length(max=255)])
    latitude = DecimalField("Широта", validators=[Optional()], places=7)
    longitude = DecimalField("Долгота", validators=[Optional()], places=7)
    coordinates_source = HiddenField(validators=[Optional(), Length(max=20)])
    responsible_id = SelectField("Ответственный", choices=[], validators=[Optional()], validate_choice=False)
    executor_id = SelectField("Исполнитель", choices=[], validators=[Optional()], validate_choice=False)
    due_at = DateTimeField("Срок выполнения", format="%Y-%m-%dT%H:%M", validators=[Optional()])
    status_code = SelectField("Статус", choices=[], validators=[Optional()], validate_choice=False)
    submit = SubmitField("Сохранить")


class DefectStatusForm(FlaskForm):
    status_code = SelectField("Статус", choices=[], validators=[DataRequired()], validate_choice=False)
    comment = TextAreaField("Комментарий", validators=[Optional(), Length(max=2000)])
    submit = SubmitField("Сменить статус")


class DefectCommentForm(FlaskForm):
    body = TextAreaField("Комментарий", validators=[DataRequired(), Length(max=5000)])
    submit = SubmitField("Добавить")


class DefectAttachmentForm(FlaskForm):
    files = MultipleFileField("Файлы", validators=[DataRequired(message="Выберите хотя бы один файл")])
    submit = SubmitField("Загрузить")


class DefectCompletionForm(FlaskForm):
    completion_date = DateField(
        "Дата выполнения",
        format="%Y-%m-%d",
        validators=[DataRequired(message="Укажите дату выполнения")],
    )
    completion_time = TimeField(
        "Время выполнения",
        format="%H:%M",
        validators=[DataRequired(message="Укажите время выполнения")],
    )
    completion_by_id = SelectField(
        "Кто выполнил",
        choices=[],
        validators=[DataRequired(message="Выберите исполнителя")],
        validate_choice=False,
    )
    completion_form_number = StringField("Номер бланка-распоряжения", validators=[Optional(), Length(max=100)])
    order_producer = StringField("Производитель работ", validators=[Optional(), Length(max=255)])
    order_crew_count = StringField("Количество человек в бригаде", validators=[Optional(), Length(max=20)])
    order_crew_lead = StringField("Член бригады / машинист", validators=[Optional(), Length(max=255)])
    order_crew_members = StringField("Состав бригады", validators=[Optional(), Length(max=500)])
    order_lift_responsible = StringField("Ответственный за автоподъёмник", validators=[Optional(), Length(max=255)])
    order_issuer = StringField("Бланк-распоряжение выдал", validators=[Optional(), Length(max=255)])
    order_briefing = StringField("Целевой инструктаж провёл", validators=[Optional(), Length(max=255)])
    completion_description = TextAreaField(
        "Описание выполнения",
        validators=[DataRequired(message="Опишите выполненные работы"), Length(max=10000)],
    )
    submit = SubmitField("Сохранить выполнение")
