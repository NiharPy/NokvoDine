"""Importing this package registers every mapper with `Base.metadata`.

Alembic's autogenerate and `create_all` both depend on that, so any new model
module must be imported here.
"""

from app.models.address import MAX_ADDRESS, DinerAddress
from app.models.audit import AdminAuditEvent
from app.models.cart import Cart, CartItem, CartStatus
from app.models.catalog import PRESENT, CatalogProduct, ProductState
from app.models.delivery import (
    LIVE,
    TERMINAL,
    CourierAccount,
    CourierProvider,
    CourierStat,
    Delivery,
    DeliveryStatus,
)
from app.models.diner import CONSENT_VERSION, Diner
from app.models.exemplar_vector import EMBEDDING_DIM, ExemplarVector
from app.models.login_code import LoginCode
from app.models.menu import MenuCategory, MenuItem
from app.models.menu_option import MAX_GROUPS, MAX_OPTIONS, MenuOption, MenuOptionGroup
from app.models.menu_import import (
    ImportStatus,
    ItemDecision,
    MenuImport,
    MenuImportItem,
)
from app.models.messaging import DinerSession, MessageStatus, ProcessedMessage
from app.models.notification import (
    Notification,
    NotificationKind,
    NotificationStatus,
)
from app.models.order import (
    COUNTED,
    LIFECYCLE,
    STATUS_LABELS,
    CancelledBy,
    Order,
    OrderItem,
    OrderStatus,
    RejectionReason,
)
from app.core.deployment import Deployment
from app.models.invoice import Invoice, InvoiceLine
from app.models.mfa import MFACredential, RecoveryCode
from app.models.llm_call import LLMCall
from app.models.outbox import OrderEventLog, OutboxEvent, OutboxStatus
from app.models.restaurant import Restaurant
from app.models.self_delivery import (
    LIVE_RUN,
    TERMINAL_RUN,
    DeliveryPartner,
    DeliveryPing,
    DeliveryRun,
    OrderFeedback,
    RunStatus,
)
from app.models.support import (
    HANDLED,
    MAX_PENALTY,
    PENALTY_STEP,
    SLA_HOURS,
    SupportTicket,
    TicketStatus,
    overdue_before,
)
from app.models.taste import (
    DinerTasteEdge,
    MenuItemTasteEdge,
    NodeType,
    Polarity,
    PreferenceSignal,
    SignalStatus,
    TasteNode,
    TasteNodeEdge,
)
from app.models.user import User, UserRole, normalize_name
from app.models.wallet import (
    CREDITS,
    DEBITS,
    LOW_BALANCE_PAISE,
    MIN_TOPUP_PAISE,
    DeliveryWallet,
    TopupStatus,
    WalletEntry,
    WalletEntryKind,
    WalletTopup,
)
from app.models.whatsapp import (
    ACTIVE,
    POLLED,
    ChannelProvider,
    ConnectionStatus,
    OnboardingMethod,
    WhatsAppAccount,
    WhatsAppAccountEvent,
)

__all__ = [
    "CourierAccount",
    "CourierProvider",
    "CourierStat",
    "Delivery",
    "DeliveryStatus",
    "DinerAddress",
    "MenuOption",
    "MenuOptionGroup",
    "MAX_GROUPS",
    "MAX_OPTIONS",
    "MAX_ADDRESS",
    "LoginCode",
    "ImportStatus",
    "ItemDecision",
    "MenuImport",
    "MenuImportItem",
    "COUNTED",
    "STATUS_LABELS",
    "RejectionReason",
    "NotificationStatus",
    "NotificationKind",
    "Notification",
    "LIFECYCLE",
    "CancelledBy",
    "CONSENT_VERSION",
    "EMBEDDING_DIM",
    "AdminAuditEvent",
    "Cart",
    "CatalogProduct",
    "ProductState",
    "PRESENT",
    "CartItem",
    "CartStatus",
    "Diner",
    "DinerSession",
    "DinerTasteEdge",
    "ExemplarVector",
    "MenuCategory",
    "MenuItem",
    "MenuItemTasteEdge",
    "MessageStatus",
    "NodeType",
    "Order",
    "OrderItem",
    "OrderEventLog",
    "OrderStatus",
    "OutboxEvent",
    "OutboxStatus",
    "Polarity",
    "PreferenceSignal",
    "ProcessedMessage",
    "Restaurant",
    "Deployment",
    "Invoice",
    "MFACredential",
    "RecoveryCode",
    "LLMCall",
    "InvoiceLine",
    "SupportTicket",
    "TicketStatus",
    "HANDLED",
    "SLA_HOURS",
    "PENALTY_STEP",
    "MAX_PENALTY",
    "overdue_before",
    "DeliveryPartner",
    "DeliveryPing",
    "DeliveryRun",
    "OrderFeedback",
    "RunStatus",
    "LIVE_RUN",
    "TERMINAL_RUN",
    "SignalStatus",
    "TasteNode",
    "TasteNodeEdge",
    "User",
    "UserRole",
    "normalize_name",
    "DeliveryWallet",
    "WalletEntry",
    "WalletEntryKind",
    "WalletTopup",
    "TopupStatus",
    "CREDITS",
    "DEBITS",
    "MIN_TOPUP_PAISE",
    "LOW_BALANCE_PAISE",
    "ACTIVE",
    "POLLED",
    "ChannelProvider",
    "ConnectionStatus",
    "OnboardingMethod",
    "WhatsAppAccount",
    "WhatsAppAccountEvent",
]
