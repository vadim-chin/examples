from django.db import models
from django.utils.translation import gettext_lazy as _


class TransactionTypeChoices(models.TextChoices):
    IN = "in", _("in")
    OUT = "out", _("out")


class TransactionStatusChoices(models.TextChoices):
    PENDING = "pending", _("pending")
    SUCCESS = "success", _("success")
    FAILED = "failed", _("failed")


class TransactionOperationChoices(models.TextChoices):
    BUY = "buy", _("buy")
    SELL = "sell", _("sell")
    TRANSFER = "transfer", _("transfer")
    TOP_UP = "top_up", _("top_up")
    OPERATOR = "operator", _("operator")
    PENALTY = "penalty", _("penalty")


class OrderStatusChoices(models.TextChoices):
    PENDING = "pending", _("pending")
    PAID = "paid", _("paid")
    CHECKING = "checking", _("checking")
    RECIPE_WAITING = "recipe_waiting", _("recipe_waiting")
    CHECKING_RECIPE = "checking_recipe", _("checking_recipe")
    CLIENT_RECALCULATED = "client_recalculated", _("client_recalculated")
    TRADER_RECALCULATED = "trader_recalculated", _("trader_recalculated")
    PROCESSING = "processing", _("processing")
    CANCELED = "canceled", _("canceled")
    EXPIRED = "expired", _("expired")
    COMPLETED = "completed", _("completed")


class TransferStatusChoices(models.TextChoices):
    PENDING = "pending", _("pending")
    PROCESSING = "processing", _("processing")
    AML_FAILED = "aml_failed", _("aml_failed")
    AML_NOT_WORKING = "aml_not_working", _("aml_not_working")
    FAILED = "failed", _("failed")
    MANUAL = "manual", _("manual")
    COMPLETED = "completed", _("completed")


class CoinTransactionStatusChoices(models.TextChoices):
    PENDING = "pending", _("pending")
    COMPLETED = "completed", _("completed")
    FAILED = "failed", _("failed")


class NotifyStatusChoices(models.TextChoices):
    AUTH_NEW = "auth_new", _("auth_new")
    AUTH_SUCCESS = "auth_success", _("auth_success")
    PASSWORD_RESET = "password_reset", _("password_reset")
    AML_FAILED = "aml_failed", _("aml_failed")
    WITHDRAW_SUCCESS = "withdraw_success", _("withdraw_success")
    WALLET_LIMIT = "wallet_limit", _("wallet_limit")


class AccountModeChoices(models.TextChoices):
    ALL = "all", _("all")
    CARD = "card", _("card")
    PHONE = "phone", _("phone")
