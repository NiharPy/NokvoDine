"""Importing this package registers every mapper with `Base.metadata`.

Alembic's autogenerate and `create_all` both depend on that, so any new model
module must be imported here.
"""

from app.models.address import MAX_ADDRESS, DinerAddress
from app.models.inbound import InboundMessage
from app.models.inventory import (
    MANUAL_REASONS,
    SYSTEM_ACTOR,
    InventoryMovement,
    MovementReason,
)
from app.models.audit import AdminAuditEvent
from app.models.onboarding_draft import (
    BANK_KEYS,
    MAX_PAYLOAD_BYTES,
    OnboardingDraft,
    scrub,
)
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
from app.models.feedback import (
    FeedbackKind,
    FeedbackStatus,
    RestaurantFeedback,
)
from app.models.login_code import LoginCode
from app.models.campaign import (
    REFUNDABLE,
    SETTLED,
    Campaign,
    CampaignRecipient,
    CampaignStatus,
    RecipientStatus,
)
from app.models.marketing_consent import (
    MARKETING_CONSENT_VERSION,
    ConsentSource,
    MarketingConsent,
)
from app.models.marketing_template import (
    APPROVED as TEMPLATE_APPROVED,
    MarketingTemplate,
)
from app.models.menu import MenuCategory, MenuItem
from app.models.menu_option import MAX_GROUPS, MAX_OPTIONS, MenuOption, MenuOptionGroup
from app.models.menu_import import (
    ImportStatus,
    ItemDecision,
    MenuImport,
    MenuImportItem,
)
from app.models.message_usage import (
    BILLED_CATEGORIES,
    MessageCategory,
    MessageUsage,
    category_of,
)
from app.models.messaging import (
    BotSentMessage,
    DinerSession,
    MessageStatus,
    ProcessedMessage,
)
from app.models.notification import (
    Notification,
    NotificationKind,
    NotificationStatus,
)
from app.models.payout import (  # noqa: F401
    LIVE_PAYOUT,
    SENT_PAYOUT,
    Payout,
    PayoutItem,
    PayoutStatus,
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
from app.models.document import REQUIRED_KINDS, DocumentKind, RestaurantDocument
from app.models.plan import BY_CODE, MONTHLY_PAISE, PLANS, Plan
from app.models.subscription import (
    CHARGE_TERMINAL,
    SERVING,
    ChargeStatus,
    MandateInstrument,
    Subscription,
    SubscriptionCharge,
    SubscriptionStatus,
)
from app.models.table import RestaurantTable
from app.models.terms import CURRENT_VERSION, TermsAcceptance
from app.models.llm_call import LLMCall
from app.models.outbox import OrderEventLog, OutboxEvent, OutboxStatus
from app.models.partner_lead import LeadStatus, PartnerLead
from app.models.restaurant import (
    BUSINESS_TYPE_COMPANY,
    BUSINESS_TYPE_SOLE_PROPRIETOR,
    BUSINESS_TYPES,
    Restaurant,
)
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
    "BANK_KEYS",
    "MAX_PAYLOAD_BYTES",
    "OnboardingDraft",
    "scrub",
    "InventoryMovement",
    "MovementReason",
    "MANUAL_REASONS",
    "SYSTEM_ACTOR",
    "Campaign",
    "CampaignRecipient",
    "CampaignStatus",
    "RecipientStatus",
    "REFUNDABLE",
    "SETTLED",
    "MarketingTemplate",
    "TEMPLATE_APPROVED",
    "MARKETING_CONSENT_VERSION",
    "ConsentSource",
    "MarketingConsent",
    "ACTIVE",
    "BILLED_CATEGORIES",
    "AdminAuditEvent",
    "BY_CODE",
    "BotSentMessage",
    "BUSINESS_TYPE_COMPANY",
    "BUSINESS_TYPE_SOLE_PROPRIETOR",
    "BUSINESS_TYPES",
    "CancelledBy",
    "Cart",
    "CartItem",
    "CartStatus",
    "CatalogProduct",
    "ChannelProvider",
    "ConnectionStatus",
    "CONSENT_VERSION",
    "COUNTED",
    "CourierAccount",
    "CourierProvider",
    "CourierStat",
    "CREDITS",
    "CURRENT_VERSION",
    "DEBITS",
    "Delivery",
    "DeliveryPartner",
    "DeliveryPing",
    "DeliveryRun",
    "DeliveryStatus",
    "DeliveryWallet",
    "Deployment",
    "Diner",
    "DinerAddress",
    "DinerSession",
    "DinerTasteEdge",
    "DocumentKind",
    "EMBEDDING_DIM",
    "ExemplarVector",
    "FeedbackKind",
    "FeedbackStatus",
    "HANDLED",
    "ImportStatus",
    "Invoice",
    "InvoiceLine",
    "ItemDecision",
    "LeadStatus",
    "LIFECYCLE",
    "LIVE_RUN",
    "LLMCall",
    "LoginCode",
    "LOW_BALANCE_PAISE",
    "MAX_ADDRESS",
    "MAX_GROUPS",
    "MAX_OPTIONS",
    "MAX_PENALTY",
    "MenuCategory",
    "MenuImport",
    "MenuImportItem",
    "MenuItem",
    "MenuItemTasteEdge",
    "MenuOption",
    "MenuOptionGroup",
    "category_of",
    "MessageCategory",
    "MessageStatus",
    "MessageUsage",
    "MFACredential",
    "MIN_TOPUP_PAISE",
    "MONTHLY_PAISE",
    "NodeType",
    "normalize_name",
    "Notification",
    "NotificationKind",
    "NotificationStatus",
    "OnboardingMethod",
    "Order",
    "OrderEventLog",
    "OrderFeedback",
    "OrderItem",
    "OrderStatus",
    "OutboxEvent",
    "OutboxStatus",
    "overdue_before",
    "PartnerLead",
    "PENALTY_STEP",
    "Plan",
    "PLANS",
    "Polarity",
    "POLLED",
    "PreferenceSignal",
    "PRESENT",
    "ProcessedMessage",
    "ProductState",
    "RecoveryCode",
    "RejectionReason",
    "REQUIRED_KINDS",
    "Restaurant",
    "RestaurantFeedback",
    "RestaurantDocument",
    "RestaurantTable",
    "RunStatus",
    "SERVING",
    "CHARGE_TERMINAL",
    "ChargeStatus",
    "MandateInstrument",
    "SignalStatus",
    "SLA_HOURS",
    "STATUS_LABELS",
    "Subscription",
    "SubscriptionCharge",
    "SubscriptionStatus",
    "SupportTicket",
    "TasteNode",
    "TasteNodeEdge",
    "TERMINAL_RUN",
    "TermsAcceptance",
    "TicketStatus",
    "TopupStatus",
    "User",
    "UserRole",
    "WalletEntry",
    "WalletEntryKind",
    "WalletTopup",
    "WhatsAppAccount",
    "WhatsAppAccountEvent",
]
