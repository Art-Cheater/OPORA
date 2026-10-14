"""Обследование объекта: опоры на карте лота, без записи в мониторинг IRZ."""

from __future__ import annotations

import uuid
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from flask import current_app, url_for
from sqlalchemy import func

from app.core.audit_service import AuditService
from app.core.exceptions import NotFoundError, ValidationError
from app.extensions import db
from app.models.enums import AuditAction, EntityType, SurveyPoleKind, SurveyPoleType
from app.models.files.attachment import Attachment
from app.models.work_objects.object_survey_pole import ObjectSurveyPole
from app.models.work_objects.work_object import WorkObject

KIND_LABELS = {
    SurveyPoleKind.EXISTING.value: "Существующая",
    SurveyPoleKind.PLANNED.value: "Новая",
}
TYPE_LABELS = {
    SurveyPoleType.CONCRETE.value: "ЖБ",
    SurveyPoleType.METAL.value: "Металлическая",
    SurveyPoleType.OTHER.value: "Другое",
}
ALLOWED_KINDS = frozenset(KIND_LABELS)
ALLOWED_TYPES = frozenset(TYPE_LABELS)
ALLOWED_SOURCES = frozenset({"gps", "manual"})
FLAG_LABELS = {
    "keep_wires": "Провода нельзя демонтировать",
    "high_voltage": "Высоковольтные провода",
    "has_cabinets": "Щиты",
}


def _as_decimal(value, *, field: str) -> Decimal:
    if value is None or value == "":
        raise ValidationError(f"Укажите {field}.")
    try:
        number = Decimal(str(value).replace(",", ".").strip())
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValidationError(f"Некорректное значение: {field}.") from exc
    if not number.is_finite():
        raise ValidationError(f"Некорректное значение: {field}.")
    return number


class ObjectSurveyService:
    @staticmethod
    def count_for_object(object_id: uuid.UUID) -> int:
        return int(
            db.session.scalar(
                db.select(func.count(ObjectSurveyPole.id)).where(
                    ObjectSurveyPole.object_id == object_id,
                    ObjectSurveyPole.active_filter(),
                )
            )
            or 0
        )

    @staticmethod
    def summary(object_id: uuid.UUID) -> dict[str, int]:
        rows = db.session.execute(
            db.select(ObjectSurveyPole.kind, func.count(ObjectSurveyPole.id))
            .where(
                ObjectSurveyPole.object_id == object_id,
                ObjectSurveyPole.active_filter(),
            )
            .group_by(ObjectSurveyPole.kind)
        ).all()
        by_kind = {kind: int(count) for kind, count in rows}
        existing = by_kind.get(SurveyPoleKind.EXISTING.value, 0)
        planned = by_kind.get(SurveyPoleKind.PLANNED.value, 0)
        return {"existing": existing, "planned": planned, "total": existing + planned}

    @classmethod
    def list_poles(cls, obj: WorkObject) -> list[ObjectSurveyPole]:
        return list(
            db.session.scalars(
                db.select(ObjectSurveyPole)
                .where(
                    ObjectSurveyPole.object_id == obj.id,
                    ObjectSurveyPole.active_filter(),
                )
                .order_by(ObjectSurveyPole.sequence, ObjectSurveyPole.created_at)
            )
        )

    @classmethod
    def get_pole(cls, obj: WorkObject, pole_id: uuid.UUID) -> ObjectSurveyPole:
        pole = db.session.scalar(
            db.select(ObjectSurveyPole).where(
                ObjectSurveyPole.id == pole_id,
                ObjectSurveyPole.object_id == obj.id,
                ObjectSurveyPole.active_filter(),
            )
        )
        if pole is None:
            raise NotFoundError("Опора обследования не найдена.")
        return pole

    @classmethod
    def to_dict(cls, pole: ObjectSurveyPole, photos: list[Attachment] | None = None) -> dict:
        flags = {
            "keep_wires": bool(pole.keep_wires),
            "high_voltage": bool(pole.high_voltage),
            "has_cabinets": bool(pole.has_cabinets),
        }
        photo_items = [
            cls.serialize_photo(item, object_id=pole.object_id, pole_id=pole.id) for item in photos or []
        ]
        return {
            "id": str(pole.id),
            "kind": pole.kind,
            "kind_label": KIND_LABELS.get(pole.kind, pole.kind),
            "pole_type": pole.pole_type,
            "type_label": TYPE_LABELS.get(pole.pole_type, pole.pole_type),
            "lat": float(pole.latitude),
            "lng": float(pole.longitude),
            "accuracy_m": float(pole.accuracy_m) if pole.accuracy_m is not None else None,
            "source": pole.source,
            "sequence": pole.sequence,
            "pole_number": pole.pole_number or "",
            "display_number": pole.pole_number or str(pole.sequence),
            "keep_wires": flags["keep_wires"],
            "high_voltage": flags["high_voltage"],
            "has_cabinets": flags["has_cabinets"],
            "flags": [
                {"code": code, "label": FLAG_LABELS[code]}
                for code, enabled in flags.items()
                if enabled
            ],
            "note": pole.note or "",
            "photos": photo_items,
            "photo_count": len(photo_items),
        }

    @classmethod
    def create_pole(cls, obj: WorkObject, payload: dict, user_id: uuid.UUID) -> ObjectSurveyPole:
        kind = cls._kind(payload.get("kind"))
        pole_type = cls._type(payload.get("pole_type"))
        lat, lng = cls._coordinates(payload.get("lat"), payload.get("lng"))
        source = cls._source(payload.get("source"))
        accuracy = cls._accuracy(payload.get("accuracy_m"))
        note = cls._note(payload.get("note"))
        existing = kind == SurveyPoleKind.EXISTING.value
        pole_number = cls._pole_number(payload.get("pole_number")) if existing else None
        keep_wires = cls._flag(payload.get("keep_wires")) if existing else False
        high_voltage = cls._flag(payload.get("high_voltage")) if existing else False
        has_cabinets = cls._flag(payload.get("has_cabinets")) if existing else False
        next_seq = (
            db.session.scalar(
                db.select(func.coalesce(func.max(ObjectSurveyPole.sequence), 0)).where(
                    ObjectSurveyPole.object_id == obj.id,
                    ObjectSurveyPole.active_filter(),
                )
            )
            or 0
        ) + 1
        pole = ObjectSurveyPole(
            object_id=obj.id,
            kind=kind,
            pole_type=pole_type,
            latitude=lat,
            longitude=lng,
            accuracy_m=accuracy,
            source=source,
            sequence=next_seq,
            pole_number=pole_number,
            keep_wires=keep_wires,
            high_voltage=high_voltage,
            has_cabinets=has_cabinets,
            note=note,
            created_by=user_id,
            updated_by=user_id,
        )
        db.session.add(pole)
        db.session.flush()
        AuditService.log(
            user_id=user_id,
            action=AuditAction.CREATE.value,
            entity_type=EntityType.WORK_OBJECT.value,
            entity_id=obj.id,
            description=f"Обследование: добавлена опора {KIND_LABELS[kind]} / {TYPE_LABELS[pole_type]}",
            new_values=cls.to_dict(pole),
        )
        db.session.commit()
        return pole

    @classmethod
    def update_pole(
        cls,
        obj: WorkObject,
        pole: ObjectSurveyPole,
        payload: dict,
        user_id: uuid.UUID,
    ) -> ObjectSurveyPole:
        old = cls.to_dict(pole)
        if "kind" in payload:
            pole.kind = cls._kind(payload.get("kind"))
        if pole.kind != SurveyPoleKind.EXISTING.value:
            pole.pole_number = None
            pole.keep_wires = False
            pole.high_voltage = False
            pole.has_cabinets = False
        if "pole_type" in payload:
            pole.pole_type = cls._type(payload.get("pole_type"))
        if "lat" in payload or "lng" in payload:
            lat, lng = cls._coordinates(
                payload.get("lat", pole.latitude),
                payload.get("lng", pole.longitude),
            )
            pole.latitude = lat
            pole.longitude = lng
        if "accuracy_m" in payload:
            pole.accuracy_m = cls._accuracy(payload.get("accuracy_m"))
        if "source" in payload:
            pole.source = cls._source(payload.get("source"))
        if "note" in payload:
            pole.note = cls._note(payload.get("note"))
        if pole.kind == SurveyPoleKind.EXISTING.value:
            if "pole_number" in payload:
                pole.pole_number = cls._pole_number(payload.get("pole_number"))
            if "keep_wires" in payload:
                pole.keep_wires = cls._flag(payload.get("keep_wires"))
            if "high_voltage" in payload:
                pole.high_voltage = cls._flag(payload.get("high_voltage"))
            if "has_cabinets" in payload:
                pole.has_cabinets = cls._flag(payload.get("has_cabinets"))
        pole.updated_by = user_id
        db.session.flush()
        AuditService.log(
            user_id=user_id,
            action=AuditAction.UPDATE.value,
            entity_type=EntityType.WORK_OBJECT.value,
            entity_id=obj.id,
            description=f"Обследование: изменена опора №{pole.sequence}",
            old_values=old,
            new_values=cls.to_dict(pole),
        )
        db.session.commit()
        return pole

    @classmethod
    def delete_pole(cls, obj: WorkObject, pole: ObjectSurveyPole, user_id: uuid.UUID) -> None:
        snapshot = cls.to_dict(pole)
        for photo in cls.list_pole_photos(pole.id):
            photo.soft_delete(deleted_by=user_id)
        pole.soft_delete(user_id)
        AuditService.log(
            user_id=user_id,
            action=AuditAction.SOFT_DELETE.value,
            entity_type=EntityType.WORK_OBJECT.value,
            entity_id=obj.id,
            description=f"Обследование: удалена опора №{pole.sequence}",
            old_values=snapshot,
        )
        db.session.commit()

    @staticmethod
    def _kind(value) -> str:
        kind = str(value or "").strip()
        if kind not in ALLOWED_KINDS:
            raise ValidationError("Укажите вид опоры: существующая или новая.")
        return kind

    @staticmethod
    def _type(value) -> str:
        pole_type = str(value or "").strip()
        if pole_type not in ALLOWED_TYPES:
            raise ValidationError("Укажите тип опоры: ЖБ, металлическая или другое.")
        return pole_type

    @staticmethod
    def _source(value) -> str:
        source = str(value or "manual").strip() or "manual"
        if source not in ALLOWED_SOURCES:
            raise ValidationError("Источник координат: gps или manual.")
        return source

    @staticmethod
    def _note(value) -> str | None:
        text = str(value or "").strip()
        return text[:500] or None

    @staticmethod
    def _pole_number(value) -> str | None:
        text = " ".join(str(value or "").split())
        return text[:64] or None

    @staticmethod
    def _flag(value) -> bool:
        if isinstance(value, bool):
            return value
        return str(value or "").strip().lower() in {"1", "true", "yes", "on"}

    @staticmethod
    def _is_photo(mime_type: str | None) -> bool:
        return (mime_type or "").lower().split(";")[0].strip().startswith("image/")

    @classmethod
    def serialize_photo(
        cls,
        attachment: Attachment,
        *,
        object_id: uuid.UUID,
        pole_id: uuid.UUID | None = None,
    ) -> dict:
        return {
            "id": str(attachment.id),
            "name": attachment.file_name,
            "pole_id": str(pole_id) if pole_id else None,
            "preview_url": url_for(
                "objects.survey_download_photo",
                object_id=object_id,
                attachment_id=attachment.id,
                inline=1,
            ),
            "download_url": url_for(
                "objects.survey_download_photo",
                object_id=object_id,
                attachment_id=attachment.id,
            ),
            "delete_url": url_for(
                "objects.survey_delete_photo",
                object_id=object_id,
                attachment_id=attachment.id,
            ),
        }

    @classmethod
    def list_general_photos(cls, object_id: uuid.UUID) -> list[Attachment]:
        return cls._list_photos(EntityType.OBJECT_SURVEY.value, object_id)

    @classmethod
    def list_pole_photos(cls, pole_id: uuid.UUID) -> list[Attachment]:
        return cls._list_photos(EntityType.OBJECT_SURVEY_POLE.value, pole_id)

    @classmethod
    def _list_photos(cls, entity_type: str, entity_id: uuid.UUID) -> list[Attachment]:
        rows = db.session.scalars(
            db.select(Attachment)
            .where(
                Attachment.entity_type == entity_type,
                Attachment.entity_id == entity_id,
                Attachment.active_filter(),
            )
            .order_by(Attachment.created_at.desc())
        )
        return [row for row in rows if cls._is_photo(row.mime_type)]

    @classmethod
    def photos_by_pole(cls, pole_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[Attachment]]:
        grouped: dict[uuid.UUID, list[Attachment]] = defaultdict(list)
        if not pole_ids:
            return grouped
        rows = db.session.scalars(
            db.select(Attachment)
            .where(
                Attachment.entity_type == EntityType.OBJECT_SURVEY_POLE.value,
                Attachment.entity_id.in_(pole_ids),
                Attachment.active_filter(),
            )
            .order_by(Attachment.created_at.desc())
        )
        for row in rows:
            if cls._is_photo(row.mime_type):
                grouped[row.entity_id].append(row)
        return grouped

    @classmethod
    def payload_for(cls, obj: WorkObject) -> dict:
        poles = cls.list_poles(obj)
        by_pole = cls.photos_by_pole([item.id for item in poles])
        general = cls.list_general_photos(obj.id)
        return {
            "poles": [cls.to_dict(item, photos=by_pole.get(item.id, [])) for item in poles],
            "photos": [cls.serialize_photo(item, object_id=obj.id) for item in general],
            "summary": cls.summary(obj.id),
        }

    @classmethod
    def get_survey_photo(cls, obj: WorkObject, attachment_id: uuid.UUID) -> Attachment:
        attachment = db.session.scalar(
            db.select(Attachment).where(
                Attachment.id == attachment_id,
                Attachment.active_filter(),
            )
        )
        if attachment is None or not cls._is_photo(attachment.mime_type):
            raise NotFoundError("Фотография не найдена.")
        if (
            attachment.entity_type == EntityType.OBJECT_SURVEY.value
            and attachment.entity_id == obj.id
        ):
            return attachment
        if attachment.entity_type == EntityType.OBJECT_SURVEY_POLE.value:
            cls.get_pole(obj, attachment.entity_id)
            return attachment
        raise NotFoundError("Фотография не найдена.")

    @classmethod
    def add_photos(
        cls,
        obj: WorkObject,
        file_storages: list,
        user_id: uuid.UUID,
        pole: ObjectSurveyPole | None = None,
    ) -> list[Attachment]:
        from app.core.upload_utils import UploadValidationError, save_upload

        if not file_storages:
            raise ValidationError("Выберите хотя бы одну фотографию.")
        max_files = int(current_app.config.get("MAX_UPLOAD_FILES", 20))
        if len(file_storages) > max_files:
            raise ValidationError(f"За один раз можно загрузить не более {max_files} файлов.")
        entity_type = (
            EntityType.OBJECT_SURVEY_POLE.value if pole is not None else EntityType.OBJECT_SURVEY.value
        )
        entity_id = pole.id if pole is not None else obj.id
        relative_dir = (
            f"objects/{obj.id}/survey/{pole.id}" if pole is not None else f"objects/{obj.id}/survey"
        )
        created: list[Attachment] = []
        names: list[str] = []
        for file_storage in file_storages:
            try:
                saved = save_upload(file_storage, relative_dir=relative_dir)
            except UploadValidationError as exc:
                raise ValidationError(str(exc)) from exc
            if not cls._is_photo(saved.mime_type):
                raise ValidationError("К обследованию можно приложить только изображения.")
            attachment = Attachment(
                uploaded_by=user_id,
                entity_type=entity_type,
                entity_id=entity_id,
                file_name=saved.file_name,
                mime_type=saved.mime_type,
                file_size=saved.file_size,
                storage_key=saved.storage_key,
                checksum=None,
                created_by=user_id,
                updated_by=user_id,
            )
            db.session.add(attachment)
            created.append(attachment)
            names.append(saved.file_name)
        if pole is not None:
            where = f"опоре {pole.pole_number or f'№{pole.sequence}'}"
        else:
            where = "обследованию"
        AuditService.log(
            user_id=user_id,
            action=AuditAction.UPDATE.value,
            entity_type=EntityType.WORK_OBJECT.value,
            entity_id=obj.id,
            description=f"Обследование: к {where} добавлены фото {', '.join(names)}",
            new_values={"photos": names, "pole_id": str(pole.id) if pole else None},
        )
        db.session.commit()
        return created

    @classmethod
    def delete_photo(cls, obj: WorkObject, attachment_id: uuid.UUID, user_id: uuid.UUID) -> None:
        attachment = cls.get_survey_photo(obj, attachment_id)
        file_name = attachment.file_name
        attachment.soft_delete(deleted_by=user_id)
        AuditService.log(
            user_id=user_id,
            action=AuditAction.SOFT_DELETE.value,
            entity_type=EntityType.WORK_OBJECT.value,
            entity_id=obj.id,
            description=f"Обследование: удалена фотография {file_name}",
            old_values={"photo": file_name},
        )
        db.session.commit()

    @staticmethod
    def _accuracy(value) -> Decimal | None:
        if value is None or value == "":
            return None
        number = _as_decimal(value, field="точность GPS")
        if number < 0 or number > 10000:
            raise ValidationError("Точность GPS вне допустимого диапазона.")
        return number.quantize(Decimal("0.01"))

    @staticmethod
    def _coordinates(lat_raw, lng_raw) -> tuple[Decimal, Decimal]:
        lat = _as_decimal(lat_raw, field="широту")
        lng = _as_decimal(lng_raw, field="долготу")
        if not Decimal("-90") <= lat <= Decimal("90"):
            raise ValidationError("Широта вне диапазона −90…90.")
        if not Decimal("-180") <= lng <= Decimal("180"):
            raise ValidationError("Долгота вне диапазона −180…180.")
        if lat == 0 and lng == 0:
            raise ValidationError("Координаты 0,0 не принимаются.")
        return lat.quantize(Decimal("0.0000001")), lng.quantize(Decimal("0.0000001"))
