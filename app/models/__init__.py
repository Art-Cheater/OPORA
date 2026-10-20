"""Реестр всех моделей SQLAlchemy для Alembic и приложения."""

from app.models.audit.audit_log import AuditLog
from app.models.auth.associations import RolePermission, UserRole
from app.models.auth.field_definition import FieldDefinition
from app.models.auth.login_log import LoginLog
from app.models.auth.permission import Permission
from app.models.auth.position import Position
from app.models.auth.role import Role
from app.models.auth.role_field_permission import RoleFieldPermission
from app.models.auth.system_module import SystemModule
from app.models.auth.user import User
from app.models.auth.webauthn import (
    UserWebAuthnCredential,
    WebAuthnChallenge,
    WebAuthnRecoveryToken,
)
from app.models.base import ActiveRecordMixin, BaseModel, utcnow
from app.models.communication.comment import Comment
from app.models.communication.message import Message
from app.models.messenger.messenger_chat_setting import MessengerChatSetting
from app.models.messenger.messenger_conversation import MessengerConversation
from app.models.messenger.messenger_message import MessengerMessage
from app.models.messenger.user_presence import UserPresence
from app.models.communication.notification import Notification
from app.models.communication.push_subscription import PushSubscription
from app.models.contracts.contract import Contract
from app.models.contracts.contract_contractor import ContractContractor
from app.models.contracts.contract_document import ContractDocument
from app.models.contracts.contract_history import ContractHistory
from app.models.contracts.contract_object import ContractObject
from app.models.contracts.contract_project import ContractProject
from app.models.contractors.contractor import Contractor
from app.models.external_projects.project import ExternalProject, ExternalProjectApprover
from app.models.agreements.pole_agreement import PoleAgreement
from app.models.agreements.pole_agreement_site import PoleAgreementSite
from app.models.eis.eis_import_event import EisImportEvent
from app.models.eis.eis_import_run import EisImportRun
from app.models.inquiries.inquiry import Inquiry
from app.models.inquiries.mailbox_state import InquiryMailboxState
from app.models.documents.personal_contract import PersonalContract
from app.models.files.attachment import Attachment
from app.models.projects.project import Project
from app.models.projects.project_document import ProjectDocument
from app.models.projects.project_history import ProjectHistory
from app.models.projects.project_member import ProjectMember
from app.models.custom_fields.custom_field import CustomField
from app.models.custom_fields.custom_field_value import CustomFieldValue
from app.models.custom_fields.field_option import FieldOption
from app.models.defects.defect import Defect
from app.models.defects.defect_category import DefectCategory
from app.models.defects.defect_history import DefectHistory
from app.models.defects.defect_status import DefectStatus
from app.models.tasks.assigned_task import AssignedTask, AssignedTaskLink
from app.models.printing import (
    PrintFile,
    PrintFloor,
    PrintGateway,
    PrintGatewayCommand,
    Printer,
    PrintJob,
    PrintJobEvent,
    PrintRoom,
)
from app.models.requests.request import Request
from app.models.requests.request_dispatcher import RequestDispatcher
from app.models.requests.request_history import RequestHistory
from app.models.requests.request_journal import RequestJournal
from app.models.requests.request_journal_counter import RequestJournalCounter
from app.models.requests.request_material import RequestMaterial
from app.models.requests.request_status import RequestStatus
from app.models.maps.work_map_point import WorkMapPoint
from app.models.geo.directory import GeoEntrance, GeoGeocodeCache, GeoHouse, GeoSettlement, GeoStreet
from app.models.waybills.waybill import Waybill
from app.models.waybills.waybill_history import WaybillHistory
from app.models.waybills.waybill_member import WaybillMember
from app.models.waybills.waybill_stop import WaybillStop
from app.models.work_plans.work_order_blank import WorkOrderBlank
from app.models.work_plans.work_plan import WorkPlan
from app.models.work_plans.work_plan_history import WorkPlanHistory
from app.models.work_plans.work_plan_item import WorkPlanItem
from app.models.tenders.tender_application import TenderApplication
from app.models.tenders.tender_document import TenderDocument
from app.models.tenders.tender_project import TenderProject
from app.models.ui.wallpaper import Wallpaper
from app.models.devices.device import Device
from app.models.devices.device_command import DeviceCommand
from app.models.irz import (
    IRZDevice,
    IRZExchangeLog,
    IRZExperiment,
    IRZMeter,
    IRZMeterSnapshot,
    IRZOperationLog,
    LightPole,
    MeterCabinetDirectory,
)
from app.models.work_objects.object_survey_pole import ObjectSurveyPole
from app.models.work_objects.work_object import WorkObject

__all__ = [
    "BaseModel",
    "ActiveRecordMixin",
    "utcnow",
    "User",
    "UserWebAuthnCredential",
    "WebAuthnChallenge",
    "WebAuthnRecoveryToken",
    "Role",
    "RoleFieldPermission",
    "FieldDefinition",
    "SystemModule",
    "Position",
    "Permission",
    "UserRole",
    "RolePermission",
    "LoginLog",
    "Request",
    "RequestDispatcher",
    "RequestJournal",
    "RequestJournalCounter",
    "RequestStatus",
    "RequestHistory",
    "RequestMaterial",
    "WorkMapPoint",
    "GeoSettlement",
    "GeoStreet",
    "GeoHouse",
    "GeoEntrance",
    "GeoGeocodeCache",
    "Defect",
    "DefectCategory",
    "DefectHistory",
    "DefectStatus",
    "AssignedTask",
    "AssignedTaskLink",
    "PrintFile",
    "PrintFloor",
    "PrintGateway",
    "PrintGatewayCommand",
    "Printer",
    "PrintJob",
    "PrintJobEvent",
    "PrintRoom",
    "Waybill",
    "WaybillHistory",
    "WaybillMember",
    "WaybillStop",
    "WorkOrderBlank",
    "WorkPlan",
    "WorkPlanHistory",
    "WorkPlanItem",
    "WorkObject",
    "ObjectSurveyPole",
    "Project",
    "ProjectMember",
    "ProjectDocument",
    "ProjectHistory",
    "TenderApplication",
    "TenderDocument",
    "TenderProject",
    "Contract",
    "ContractContractor",
    "ContractDocument",
    "ContractHistory",
    "ContractObject",
    "ContractProject",
    "Contractor",
    "ExternalProject",
    "ExternalProjectApprover",
    "PoleAgreement",
    "PoleAgreementSite",
    "EisImportRun",
    "EisImportEvent",
    "Inquiry",
    "InquiryMailboxState",
    "Message",
    "MessengerChatSetting",
    "MessengerConversation",
    "MessengerMessage",
    "UserPresence",
    "Notification",
    "PushSubscription",
    "Comment",
    "Attachment",
    "PersonalContract",
    "CustomField",
    "CustomFieldValue",
    "FieldOption",
    "AuditLog",
    "Wallpaper",
    "Device",
    "DeviceCommand",
    "IRZExchangeLog",
    "IRZExperiment",
    "IRZDevice",
    "IRZMeter",
    "IRZMeterSnapshot",
    "IRZOperationLog",
    "LightPole",
    "MeterCabinetDirectory",
]
