import decimal
import logging
import os
import urllib

# import functools
# import hashlib
from typing import final
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinLengthValidator, RegexValidator
from django.db import models, transaction
from django.utils.deconstruct import deconstructible
from django.utils.translation import gettext_lazy as _
from luhnformula import luhnformula as lf

from server.apps.common import fields as common_fields
from server.apps.common import geoip as common_geoip
from server.apps.common import models as common_models
from server.apps.common import utils as common_utils
from server.apps.common import web3 as common_web3
from server.apps.market import choices as market_choices

# from server.apps.market import states as market_states
from server.apps.user import models as user_models
from server.settings.components import config

# from server.service.storages import OverwriteStorage

logger = logging.getLogger(__name__)


def validate_card_number(value):
    if value.startswith("deleted_"):
        return
    if not lf.isvalid(value):
        raise ValidationError(_("card number is not valid"))


def validate_phone_number(value):
    if value and not value.startswith("+"):
        raise ValidationError(_("phone number must start with '+'"))


class Country(common_models.AbstractDefaultModel):
    code = models.CharField(
        verbose_name=_("code"), max_length=2, primary_key=True
    )
    title = models.CharField(
        verbose_name=_("title"), max_length=255, unique=True
    )

    class Meta:
        verbose_name = _("country")
        verbose_name_plural = _("countries")


class Bank(common_models.AbstractDefaultModel):
    id = models.SlugField(
        verbose_name=_("id"), max_length=255, primary_key=True
    )
    country = models.ForeignKey(
        verbose_name=_("country"), to=Country, on_delete=models.CASCADE
    )
    tier = models.PositiveSmallIntegerField(
        verbose_name=_("tier"),
        default=0,
    )
    name = models.CharField(verbose_name=_("name"), max_length=255, unique=True)

    is_standard = models.BooleanField(
        verbose_name=_("is standard"),
        default=True,
    )
    is_sbp = models.BooleanField(
        verbose_name=_("is sbp"),
        default=False,
    )
    icon = models.FileField(
        verbose_name=_("icon"),
        upload_to="banks/",
        null=True,
        blank=True,
        # storage=OverwriteStorage(),
    )
    phones = models.JSONField(
        verbose_name=_("phones"),
        default=list,
    )

    class Meta:
        verbose_name = _("bank")
        verbose_name_plural = _("banks")


class Currency(common_models.AbstractDefaultModel):
    name = models.CharField(verbose_name=_("name"), max_length=255, unique=True)
    code = models.CharField(
        verbose_name=_("code"), max_length=32, primary_key=True
    )
    is_fiat = models.BooleanField(
        verbose_name=_("is fiat"),
        default=False,
    )

    precision = models.PositiveSmallIntegerField(
        verbose_name=_("precision"),
        default=2,
    )

    def __str__(self):
        return self.code

    def save(self, *args, **kwargs):
        if self.code:
            self.code = self.code.lower()
        super().save(*args, **kwargs)

    class Meta:
        verbose_name = _("currency")
        verbose_name_plural = _("currencies")


class CurrencyRate(common_models.AbstractDefaultModel):
    constraint = models.CharField(
        verbose_name=_("constraint"),
        max_length=255,
        unique=True,
    )

    src_currency = models.ForeignKey(
        verbose_name=_("src currency"),
        to=Currency,
        related_name="%(class)s_src_currency_set",
        on_delete=models.CASCADE,
    )

    src_scale = models.PositiveSmallIntegerField(
        verbose_name=_("src currency scale"),
        default=2,
    )

    src_value_raw = models.CharField(
        verbose_name=_("src currency value"), max_length=255, default="1"
    )

    dst_currency = models.ForeignKey(
        verbose_name=_("dst currency"),
        to=Currency,
        related_name="%(class)s_dst_currency_set",
        on_delete=models.CASCADE,
    )

    dst_scale = models.PositiveSmallIntegerField(
        verbose_name=_("dst currency scale"),
        default=2,
    )

    dst_value_raw = models.CharField(
        verbose_name=_("dst currency value"), max_length=255, default="1"
    )

    @staticmethod
    def quantize(value, scale):
        return decimal.Decimal(value).quantize(
            decimal.Decimal(f"1.{'0' * scale}"),
            rounding=decimal.ROUND_HALF_UP,
        )

    @property
    def src_one_rate(self):
        # for one unit of src currency
        return CurrencyRate.quantize(
            self.dst_value / self.src_value, self.dst_scale
        )

    @property
    def dst_one_rate(self):
        # for one unit of dst currency
        return CurrencyRate.quantize(
            self.src_value / self.dst_value, self.src_scale
        )

    @property
    def dst_value(self):
        return CurrencyRate.quantize(self.dst_value_raw, self.dst_scale)

    @property
    def src_value(self):
        return CurrencyRate.quantize(self.src_value_raw, self.src_scale)

    # TODO: DEPRECATED, use RateManager
    def convert_src_to_dst(self, src_amount):
        return CurrencyRate.quantize(
            src_amount * self.src_one_rate, self.dst_scale
        )

    # TODO: DEPRECATED, use RateManager
    def convert_dst_to_src(self, dst_amount):
        return CurrencyRate.quantize(
            dst_amount * self.dst_one_rate, self.src_scale
        )

    def __str__(self):
        return f"{self.src_currency.code} -> {self.dst_currency.code}"

    class Meta:
        verbose_name = _("currency rate")
        verbose_name_plural = _("currency rates")

    def save(self, *args, **kwargs):
        from server.apps.market import utils as market_utils

        market_utils.rate.cache_clear()

        self.constraint = f"{self.src_currency.code}_{self.dst_currency.code}"

        super().save(*args, **kwargs)


class CurrencyRateHistory(common_models.AbstractDefaultModel):
    currency_rate = models.ForeignKey(
        verbose_name=_("rate"),
        to=CurrencyRate,
        on_delete=models.CASCADE,
    )

    src_value_raw = common_fields.money_field(
        verbose_name=_("src value raw"),
    )

    dst_value_raw = common_fields.money_field(
        verbose_name=_("dst value raw"),
    )

    @property
    def src_value(self):
        return CurrencyRate.quantize(
            self.src_value_raw, self.currency_rate.src_scale
        )

    @property
    def dst_value(self):
        return CurrencyRate.quantize(
            self.dst_value_raw, self.currency_rate.dst_scale
        )

    class Meta:
        verbose_name = _("currency rate history")
        verbose_name_plural = _("currency rate histories")
        indexes = [
            models.Index(
                fields=["src_value_raw", "dst_value_raw", "updated_at"]
            ),
        ]


class CurrencyRateHistoryProxy:
    def __init__(self, crh):
        self.crh = crh

    def __getattribute__(self, item):
        if item == "crh":
            return object.__getattribute__(self, item)
        if item in ["src_value", "dst_value", "dst_value_raw", "src_value_raw"]:
            return getattr(self.crh, item)

        return getattr(self.crh.currency_rate, item)


def get_hex_uuid():
    return uuid4().hex


class Order(common_models.AbstractDefaultModel):
    src_country = models.ForeignKey(
        verbose_name=_("src country"),
        to=Country,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )
    src_user = models.ForeignKey(
        verbose_name=_("src user"),
        to=user_models.User,
        on_delete=models.CASCADE,
        related_name="%(class)s_src_user_set",
    )

    src_amount = common_fields.money_field(
        verbose_name=_("source amount"),
        null=True,
        blank=True,
    )
    # deprecated, actual amount is src_amount
    src_amount_exact = common_fields.money_field(
        verbose_name=_("source amount exact"),
        null=True,
        blank=True,
    )
    src_amount_old = common_fields.money_field(
        verbose_name=_("source amount old"),
        null=True,
        blank=True,
    )
    src_currency = models.ForeignKey(
        verbose_name=_("source currency"),
        to=Currency,
        on_delete=models.CASCADE,
        related_name="%(class)s_src_currency_set",
    )

    src_card = models.ForeignKey(
        verbose_name=_("source card"),
        to="Card",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        validators=[MinLengthValidator(6)],
    )

    src_card_number = models.CharField(
        verbose_name=_("source card number"),
        max_length=255,
        null=True,
        blank=True,
    )

    src_phone = models.CharField(
        verbose_name=_("source phone"),
        max_length=255,
        null=True,
        blank=True,
        validators=[validate_phone_number],
    )

    src_wallet = models.ForeignKey(
        verbose_name=_("source wallet"),
        to="Wallet",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="%(class)s_src_wallet_set",
    )

    src_is_sbp = models.BooleanField(
        verbose_name=_("is sbp"),
        default=False,
    )

    src_personal_id = models.CharField(
        verbose_name=_("personal id"),
        max_length=255,
        null=True,
        blank=True,
    )
    src_bank = models.ForeignKey(
        verbose_name=_("source bank"),
        to=Bank,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="%(class)s_src_bank_set",
    )

    dst_user = models.ForeignKey(
        verbose_name=_("dst user"),
        to=user_models.User,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="%(class)s_dst_user_set",
    )
    dst_card = models.ForeignKey(
        verbose_name=_("destination card"),
        to="Card",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="%(class)s_dst_card_set",
    )
    dst_wallet = models.ForeignKey(
        verbose_name=_("destination wallet"),
        to="Wallet",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="%(class)s_dst_wallet_set",
    )
    dst_amount = common_fields.money_field(
        verbose_name=_("destination amount"),
        null=True,
        blank=True,
    )

    dst_currency = models.ForeignKey(
        verbose_name=_("destination currency"),
        to=Currency,
        on_delete=models.CASCADE,
        related_name="%(class)s_dst_currency_set",
    )

    dst_personal_id = models.CharField(
        verbose_name=_("personal id"),
        max_length=255,
        null=True,
        blank=True,
    )

    expired_at = models.DateTimeField(
        verbose_name=_("expired at"), null=True, blank=True
    )

    status = models.CharField(
        verbose_name=_("status"),
        max_length=255,
        choices=market_choices.OrderStatusChoices.choices,
        default=market_choices.OrderStatusChoices.PENDING,
        db_index=True,
    )

    status_description = models.TextField(
        verbose_name=_("status description"),
        blank=True,
    )

    status_recalculated_attempts = models.PositiveIntegerField(
        verbose_name=_("status recalculated attempts"),
        default=0,
    )

    amount_provider = common_fields.money_field(
        verbose_name=_("amount provider"),
        default=0,
    )

    amount_client = common_fields.money_field(
        verbose_name=_("amount client"),
        default=0,
    )

    amount_trader = common_fields.money_field(
        verbose_name=_("amount trader"),
        default=0,
    )

    amount_provider_fee = common_fields.money_field(
        verbose_name=_("amount provider fee"),
        default=0,
    )

    is_standard_bank = models.BooleanField(
        verbose_name=_("is standard bank"),
        default=True,
    )
    # we need only one active order for order card and unique amount_exact
    trader_card_amount_constraint = models.CharField(
        verbose_name=_("trader card amount constraint"),
        max_length=255,
        unique=True,
        default=get_hex_uuid,
    )

    @property
    def dst_phone(self):
        if self.dst_card is None:
            return ""
        if not self.dst_card.is_phone_active:
            return ""

        return self.dst_card.phone_number

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)

        # save original values, when the model is loaded from the database,
        # in a separate attribute on the model
        instance._prev_instance = dict(zip(field_names, values))

        return instance

    @classmethod
    def trader_card_amount_constraint_gen(cls, dst_card_id, amount):
        return str(dst_card_id) + str(amount)

    def save(self, *args, **kwargs):
        if self.src_amount_old is None:
            self.src_amount_old = self.src_amount

        # client sell crypto, we don't care about auto confirm payment, because
        # auto confirm payment is only for buy crypto
        if "update_fields" in kwargs:
            kwargs["update_fields"].append("trader_card_amount_constraint")

        if not self.src_currency.is_fiat or self.dst_card is None:
            self.trader_card_amount_constraint = uuid4().hex
        else:

            if (
                self.status
                in [
                    market_choices.OrderStatusChoices.COMPLETED,
                    market_choices.OrderStatusChoices.CANCELED,
                    market_choices.OrderStatusChoices.EXPIRED,
                ]
                and self.src_amount is not None
            ):
                self.trader_card_amount_constraint = uuid4().hex
            else:
                self.trader_card_amount_constraint = (
                    Order.trader_card_amount_constraint_gen(
                        self.dst_card.pk, self.src_amount
                    )
                )

        super().save(*args, **kwargs)

    class Meta:
        verbose_name = _("order")
        verbose_name_plural = _("orders")
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                condition=models.Q(src_user__isnull=False)
                & models.Q(src_personal_id__isnull=False),
                fields=["src_user", "src_personal_id"],
                name="unique_user_src_personal_id",
            ),
            models.UniqueConstraint(
                condition=models.Q(dst_user__isnull=False)
                & models.Q(dst_personal_id__isnull=False),
                fields=["dst_user", "dst_personal_id"],
                name="unique_user_dst_personal_id",
            ),
        ]


@final
class UserOrderStat(common_models.AbstractDefaultModel):
    user = models.OneToOneField(
        verbose_name=_("user"),
        to=user_models.User,
        on_delete=models.CASCADE,
        unique=True,
    )

    num_active_orders = models.PositiveIntegerField(
        verbose_name=_("num active orders"), default=0
    )

    class Meta:
        verbose_name = _("user order stat")
        verbose_name_plural = _("user order stats")


@final
class Transaction(common_models.AbstractDefaultModel):
    user = models.ForeignKey(
        verbose_name=_("user"),
        to=user_models.User,
        on_delete=models.CASCADE,
    )

    operator = models.ForeignKey(
        verbose_name=_("operator"),
        to=user_models.User,
        on_delete=models.CASCADE,
        blank=True,
        null=True,
        related_name="%(class)s_operator_set",
    )

    amount_before = common_fields.money_field(verbose_name=_("amount before"))
    amount_after = common_fields.money_field(verbose_name=_("amount after"))

    amount = common_fields.money_field(verbose_name=_("amount"))

    order = models.ForeignKey(
        verbose_name=_("order"),
        to="Order",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )

    wallet = models.ForeignKey(
        verbose_name=_("wallet"),
        to="Wallet",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )

    extra_data = models.JSONField(
        verbose_name=_("extra data"), null=True, blank=True
    )

    comment = models.CharField(
        verbose_name=_("comment"),
        max_length=255,
        null=True,
        blank=True,
    )

    transaction_type = models.CharField(
        verbose_name=_("transaction type"),
        max_length=255,
        choices=market_choices.TransactionTypeChoices.choices,
    )

    transaction_operation = models.CharField(
        verbose_name=_("transaction operation"),
        max_length=255,
        choices=market_choices.TransactionOperationChoices.choices,
    )

    class Meta:
        verbose_name = _("transaction")
        verbose_name_plural = _("transactions")


class AbstractContractLimit(common_models.AbstractDefaultModel):
    # amount per contract
    limit_amount_contract = common_fields.money_field(
        verbose_name=_("limit amount per contract"), default=0
    )
    # amount sum for whole period, when is_limit_amount_24h is False
    limit_amount = common_fields.money_field(
        verbose_name=_("limit amount for whole period"),
        default=0,
    )

    # amount per 24h, when is_limit_amount_24h is True
    limit_amount_24h = common_fields.money_field(
        verbose_name=_("limit amount 24h"),
        default=0,
    )
    # num contracts per 24h
    limit_qty_24h = models.PositiveIntegerField(
        verbose_name=_("limit qty 24h"),
        default=0,
    )
    # switch between limit_amount and limit_amount_24h
    is_limit_amount_24h = models.BooleanField(
        verbose_name=_("is limit amount 24h"),
        default=False,
    )

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    class Meta:
        abstract = True


@final
class Wallet(common_models.AbstractDefaultModel):
    user = models.ForeignKey(
        verbose_name=_("user"),
        to=user_models.User,
        on_delete=models.CASCADE,
    )

    name = models.CharField(
        verbose_name=_("name"),
        max_length=255,
    )

    currency = models.ForeignKey(
        verbose_name=_("currency"),
        to=Currency,
        on_delete=models.CASCADE,
    )

    # current balance
    balance = common_fields.money_field(
        verbose_name=_("balance"),
        default=0,
    )

    # balance in orders
    balance_locked = common_fields.money_field(
        verbose_name=_("amount frozen"),
        default=0,
    )
    balance_free = common_fields.money_field(
        verbose_name=_("balance free"),
        default=0,
    )

    address = models.ForeignKey(
        verbose_name=_("address"),
        to="Address",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )

    refresh_balance_at = models.DateTimeField(
        verbose_name=_("refresh balance at"),
        null=True,
        blank=True,
    )

    recent_income_txid = models.CharField(
        verbose_name=_("recent income txid"),
        max_length=255,
        null=True,
        blank=True,
    )

    def freezing_balance_refresh(self, is_fiat=True):
        if is_fiat:
            query = {
                "dst_wallet": self,
                "dst_currency": self.currency,
            }
        else:
            query = {
                "src_wallet": self,
                "src_currency": self.currency,
            }

        if self.user.userrole_set.filter(role__slug="trader").exists():
            sum_name = "amount_trader"
        else:
            sum_name = "amount_client"

        active_orders_data = (
            Order.objects.filter(
                **query,
            )
            .exclude(
                status__in=[
                    market_choices.OrderStatusChoices.CANCELED,
                    market_choices.OrderStatusChoices.EXPIRED,
                    market_choices.OrderStatusChoices.COMPLETED,
                ]
            )
            .aggregate(amount=models.Sum(sum_name))
        )

        active_orders_amount_sum = active_orders_data["amount"] or 0

        self.balance_locked = active_orders_amount_sum
        self.balance_free = self.balance - active_orders_amount_sum

        self.save(update_fields=["balance_locked", "balance_free"])

    @property
    def crypto_address(self):
        return self.address.address if self.address else None

    @classmethod
    def get_or_create_by_currency(cls, user, currency, wallet_name=None):
        query: dict = (
            {"user_id": user} if isinstance(user, int) else {"user": user}
        )

        if isinstance(currency, str):
            code = currency
            query["currency_id"] = currency
        else:
            code = currency.code
            query["currency"] = currency

        if wallet_name is None:
            wallet_name = code

        wallet, is_created = cls.objects.get_or_create(**query)

        if is_created and code in ["usdt", "trx"]:
            # set usdt address for wallet
            ca, data = Address.crypto_address_create(code)

            address = Address.objects.create(
                **query,
                is_external=False,
                address=ca,
                data=data,
            )

            wallet.address = address
            wallet.name = wallet_name
            wallet.save(update_fields=["address", "name"])

        return wallet, is_created

    def generate_address(self):
        if self.address is not None:
            ...
            # TODO: check that transactions are not present
            # if exist, then raise exception
            # return
        with transaction.atomic():
            manager = common_web3.managers[self.currency.code]()
            web3_address = manager.address_create()
            address = Address.objects.create(
                user=self.user,
                currency=self.currency,
                address=web3_address["address"],
                data=web3_address,
                is_external=False,
            )
            self.address = address
            self.save(update_fields=["address"])

    # TODO: add fields
    class Meta:
        unique_together = ["user", "currency"]

        verbose_name = _("wallet")
        verbose_name_plural = _("wallets")


class Card(AbstractContractLimit):
    user = models.ForeignKey(
        verbose_name=_("user"),
        to=user_models.User,
        on_delete=models.CASCADE,
    )

    currency = models.ForeignKey(
        verbose_name=_("currency"),
        to=Currency,
        on_delete=models.CASCADE,
    )

    phone_number = models.CharField(
        verbose_name=_("phone number"),
        max_length=255,
        null=True,
        blank=True,
        validators=[validate_phone_number],
    )

    bank = models.ForeignKey(
        verbose_name=_("bank"),
        to=Bank,
        on_delete=models.CASCADE,
        blank=True,
        null=True,
    )

    number = models.CharField(
        verbose_name=_("number"),
        max_length=255,
        unique=True,
        validators=[
            validate_card_number,
        ],
    )

    fio = models.CharField(
        verbose_name=_("fio"),
        max_length=255,
        null=True,
        blank=True,
    )

    search_number = models.CharField(
        verbose_name=_("search number"),
        max_length=255,
        null=True,
        db_index=True,
    )

    current_amount = models.PositiveBigIntegerField(
        verbose_name=_("current amount"), default=0
    )

    description = models.CharField(
        verbose_name=_("description"),
        max_length=255,
        blank=True,
        null=True,
    )
    is_published = models.BooleanField(
        verbose_name=_("is published"),
        default=False,
        blank=True,
    )

    account_mode = models.CharField(
        verbose_name=_("account mode"),
        max_length=255,
        choices=market_choices.AccountModeChoices.choices,
        default=market_choices.AccountModeChoices.ALL,
    )

    # TODO: implement populating
    paid_out = common_fields.money_field(
        verbose_name=_("paid out"),
        default=0,
    )

    is_card_active = models.BooleanField(
        verbose_name=_("is card active"),
        default=True,
    )

    is_phone_active = models.BooleanField(
        verbose_name=_("is phone active"),
        default=True,
    )

    is_account_active = models.BooleanField(
        verbose_name=_("is account active"),
        default=True,
    )

    def save(self, *args, **kwargs):
        # because we can parse from cabinets only last 4 digits of card number
        self.search_number = self.number[-4:]

        super().save(*args, **kwargs)

    class Meta:
        verbose_name = _("card")
        verbose_name_plural = _("cards")
        ordering = ["-created_at"]


class MobileCard(common_models.AbstractDefaultModel):
    number = models.CharField(
        verbose_name=_("number"),
        max_length=4,
        db_index=True,
        validators=[
            RegexValidator(
                regex=r"^\d{4}$",
                message=_("Number must be exactly 4 digits"),
            ),
        ],
    )

    user = models.ForeignKey(
        verbose_name=_("user"),
        to=user_models.User,
        on_delete=models.CASCADE,
    )
    bank = models.ForeignKey(
        verbose_name=_("bank"),
        to=Bank,
        on_delete=models.CASCADE,
    )

    phone_number = models.CharField(
        verbose_name=_("phone number"),
        max_length=255,
        null=True,
        blank=True,
        validators=[validate_phone_number],
    )

    description = models.TextField(
        verbose_name=_("description"),
        null=True,
        blank=True,
    )

    class Meta:
        verbose_name = _("mobile card")
        verbose_name_plural = _("mobile cards")
        ordering = ["-created_at"]

        constraints = [
            models.UniqueConstraint(
                fields=["number", "bank"], name="unique_mobile_card_number_bank"
            ),
        ]


class TraderCard(Card):
    @property
    def wallet(self):
        return Wallet.objects.filter(pk=self.wallet_id).first()

    class Meta:
        proxy = True


class AbstractCurrentContractLimit(common_models.AbstractDefaultModel):
    date = models.DateField(verbose_name=_("date"))

    amount_24h = models.PositiveIntegerField(
        verbose_name=_("amount 24h"),
        default=0,
    )

    qty_24h = models.PositiveIntegerField(
        verbose_name=_("qty 24h"),
        default=0,
    )

    class Meta:
        abstract = True


@final
class CardCurrentLimit(AbstractCurrentContractLimit):
    card = models.ForeignKey(
        verbose_name=_("card"),
        to="Card",
        on_delete=models.CASCADE,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["card", "date"], name="unique_card_date"
            ),
        ]
        verbose_name = _("current card limit")
        verbose_name_plural = _("current card limits")


# TODO: remove, deprecated!!!
@final
class ViewCardStat(models.Model):
    user = models.ForeignKey(
        verbose_name=_("user"),
        to=user_models.User,
        on_delete=models.DO_NOTHING,
    )
    currency = models.ForeignKey(
        verbose_name=_("currency"),
        to=Currency,
        on_delete=models.DO_NOTHING,
    )
    number = models.CharField(
        verbose_name=_("number"),
        max_length=255,
    )
    fio = models.CharField(
        verbose_name=_("fio"),
        max_length=255,
    )
    phone_number = models.CharField(
        verbose_name=_("phone number"),
        max_length=255,
    )
    dst_amount = common_fields.money_field(
        verbose_name=_("dst amount"),
    )

    current_amount = common_fields.money_field(
        verbose_name=_("current amount"),
    )
    limit_amount = common_fields.money_field(
        verbose_name=_("limit amount"),
    )
    limit_amount_contract = common_fields.money_field(
        verbose_name=_("limit amount contract")
    )
    limit_amount_24h = common_fields.money_field(
        verbose_name=_("limit amount 24h"),
    )
    limit_qty_24h = common_fields.money_field(
        verbose_name=_("qty 24h"),
    )
    current_qty_24h = common_fields.money_field(
        verbose_name=_("current qty 24h"),
    )
    frozen_sum = common_fields.money_field(
        verbose_name=_("frozen sum"),
    )
    is_limit_amount_24h = models.BooleanField(
        verbose_name=_("is limit amount 24h")
    )
    day_sum = common_fields.money_field(
        verbose_name=_("day sum"),
    )

    bank = models.ForeignKey(
        verbose_name=_("bank"),
        to=Bank,
        blank=True,
        null=True,
        on_delete=models.DO_NOTHING,
    )

    description = models.CharField(
        verbose_name=_("description"),
        max_length=255,
    )
    order_count = models.PositiveIntegerField(
        verbose_name=_("order count"),
    )
    is_published = models.BooleanField(verbose_name=_("is_published"))

    class Meta:
        managed = False
        db_table = "pks_market_cardstat"

        verbose_name = _("card stat")
        verbose_name_plural = _("card stats")


@final
class ViewTraderCard(AbstractCurrentContractLimit, AbstractContractLimit):
    user = models.ForeignKey(
        verbose_name=_("user"),
        to=user_models.User,
        on_delete=models.CASCADE,
    )

    currency = models.ForeignKey(
        verbose_name=_("currency"),
        to=Currency,
        on_delete=models.CASCADE,
    )

    wallet = models.ForeignKey(
        verbose_name=_("wallet"),
        to=Wallet,
        on_delete=models.CASCADE,
    )

    wallet_balance = common_fields.money_field(
        verbose_name=_("wallet balance"),
        default=0,
    )

    wallet_currency = models.ForeignKey(
        verbose_name=_("wallet currency"),
        to=Currency,
        on_delete=models.CASCADE,
        related_name="%(class)s_wallet_currency_set",
    )

    is_published = models.BooleanField(
        verbose_name=_("is published"),
        default=True,
    )

    tier = models.PositiveSmallIntegerField(
        verbose_name=_("tier"),
        default=0,
    )

    account_mode = models.CharField(
        verbose_name=_("account mode"),
        max_length=255,
        choices=market_choices.AccountModeChoices.choices,
        default=market_choices.AccountModeChoices.ALL,
    )

    date = models.DateField(verbose_name=_("date"))

    paid_out = common_fields.money_field(
        verbose_name=_("paid out"),
    )

    class Meta:
        managed = False
        db_table = "pks_market_tradercard"

        verbose_name = _("trader card")
        verbose_name_plural = _("trader cards")


@final
class OrderSend(common_models.AbstractDefaultModel):
    user = models.ForeignKey(
        verbose_name=_("user"), to=user_models.User, on_delete=models.CASCADE
    )
    currency = models.ForeignKey(
        verbose_name=_("currency"), to=Currency, on_delete=models.CASCADE
    )
    wallet = models.ForeignKey(
        verbose_name=_("wallet"), to=Wallet, on_delete=models.CASCADE
    )
    amount = common_fields.money_field(verbose_name=_("amount"))

    src_address = models.ForeignKey(
        verbose_name=_("src address"),
        to="Address",
        on_delete=models.CASCADE,
        blank=True,
        null=True,
        related_name="src_address",
    )
    txid = models.CharField(
        verbose_name=_("txid"), max_length=255, unique=True, null=True
    )

    # external address for withdraw
    address = models.ForeignKey(
        verbose_name=_("dst address"),
        to="Address",
        on_delete=models.CASCADE,
    )
    pid = models.CharField(
        verbose_name=_("pid"), max_length=255, null=True, blank=True
    )

    transfer_status = models.CharField(
        verbose_name=_("transfer status"),
        max_length=255,
        choices=market_choices.TransferStatusChoices.choices,
        default=market_choices.TransferStatusChoices.PENDING,
    )

    transfer_status_description = models.TextField(
        verbose_name=_("transfer status description"),
    )

    status = models.CharField(
        verbose_name=_("status"),
        max_length=255,
        choices=market_choices.CoinTransactionStatusChoices.choices,
        default=market_choices.CoinTransactionStatusChoices.PENDING,
        db_index=True,
    )

    @property
    def crypto_address(self):
        return self.address.address if self.address else None

    @property
    def tx_link(self):
        if self.txid is None:
            return ""
        return f"{config('WEB3_TRON_URL')}#/transaction/{self.txid}"

    class Meta:
        verbose_name = _("order send")
        verbose_name_plural = _("orders send")
        ordering = ["-created_at"]


class Address(common_models.AbstractDefaultModel):
    user = models.ForeignKey(
        verbose_name=_("user"),
        to=user_models.User,
        on_delete=models.CASCADE,
        blank=True,
        null=True,
    )
    # address for withdraw is external
    is_external = models.BooleanField(verbose_name=_("is external"))

    address = models.CharField(
        verbose_name=_("address"), max_length=255, unique=True
    )
    currency = models.ForeignKey(
        verbose_name=_("currency"), to=Currency, on_delete=models.CASCADE
    )

    amount = common_fields.money_field(
        verbose_name=_("amount"), default=0, db_index=True
    )

    data = models.JSONField(verbose_name=_("data"), null=True, blank=True)

    is_aml_ban = models.BooleanField(
        verbose_name=_("is aml ban"), default=False
    )

    locked_by_order_send = models.ForeignKey(
        verbose_name=_("locked by order"),
        to=OrderSend,
        blank=True,
        null=True,
        on_delete=models.CASCADE,
        related_name="locked_by_order_send",
    )

    is_locked = models.BooleanField(
        default=False,
    )

    @classmethod
    def crypto_address_create(cls, code):
        web3_address = common_web3.managers[code]().address_create()
        return web3_address["address"], web3_address

    class Meta:
        verbose_name = _("address")
        verbose_name_plural = _("addresses")

        constraints = [
            models.CheckConstraint(
                check=models.Q(is_external=True) | models.Q(data__isnull=False),
                name="is_external_or_data_not_null",
            )
        ]


class BaseCoinTransaction(common_models.AbstractDefaultModel):
    user = models.ForeignKey(
        verbose_name=_("user"),
        to=user_models.User,
        on_delete=models.CASCADE,
        blank=True,
        null=True,
    )

    # address registered in paykins
    address = models.ForeignKey(
        verbose_name=_("address"),
        to=Address,
        on_delete=models.CASCADE,
        blank=True,
        null=True,
    )

    src_crypto_address = models.CharField(
        verbose_name=_("src crypto address"),
        max_length=255,
        null=True,
        blank=True,
        db_index=True,
    )

    dst_crypto_address = models.CharField(
        verbose_name=_("dst crypto address"),
        max_length=255,
        null=True,
        blank=True,
        db_index=True,
    )

    amount = common_fields.money_field(verbose_name=_("amount"), default=0)
    txid = models.CharField(
        verbose_name=_("txid"), max_length=255, unique=True, null=True
    )
    data = models.JSONField(verbose_name=_("data"), blank=True, null=True)

    status = models.CharField(
        verbose_name=_("status"),
        max_length=255,
        choices=market_choices.CoinTransactionStatusChoices.choices,
        default=market_choices.CoinTransactionStatusChoices.PENDING,
        db_index=True,
    )

    completed_at = models.DateTimeField(
        verbose_name=_("completed at"), null=True, blank=True
    )

    order_send = models.ForeignKey(
        verbose_name=_("order send"),
        to=OrderSend,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )

    error_code = models.CharField(
        verbose_name=_("error code"),
        max_length=255,
        null=True,
        blank=True,
    )
    error_description = models.TextField(
        verbose_name=_("error description"),
        null=True,
        blank=True,
    )

    currency = models.ForeignKey(
        verbose_name=_("currency"),
        to=Currency,
        on_delete=models.CASCADE,
        blank=True,
        null=True,
    )

    is_aml_pending = models.BooleanField(
        verbose_name=_("is aml pending"), default=True
    )

    transaction_type = models.CharField(
        verbose_name=_("transaction type"),
        max_length=255,
        choices=market_choices.TransactionTypeChoices.choices,
    )

    @property
    def tx_link(self):
        return f"{config('WEB3_TRON_URL')}#/transaction/{self.txid}"

    @property
    def crypto_address(self):
        return self.address.address if self.address else None

    class Meta:
        abstract = True


class CoinTransaction(BaseCoinTransaction):
    class Meta:
        verbose_name = _("coin transaction")
        verbose_name_plural = _("coin transactions")


class InternalCoinTransaction(BaseCoinTransaction):
    class Meta:
        verbose_name = _("internal coin transaction")
        verbose_name_plural = _("internal coin transactions")


class AbstracStatusLog(common_models.AbstractDefaultModel):
    status_before = models.CharField(
        verbose_name=_("status before"), max_length=255, blank=True, null=True
    )
    status_after = models.CharField(
        verbose_name=_("status after"), max_length=255, blank=True, null=True
    )
    extra_data = models.JSONField(
        verbose_name=_("extra data"), blank=True, null=True
    )

    class Meta:
        abstract = True


class OrderStatusLog(AbstracStatusLog):
    order = models.ForeignKey(
        verbose_name=_("order"), to=Order, on_delete=models.CASCADE
    )

    class Meta:
        verbose_name = _("order status log")
        verbose_name_plural = _("order status logs")


class OrderSendStatusLog(AbstracStatusLog):
    order = models.ForeignKey(
        verbose_name=_("order"), to=OrderSend, on_delete=models.CASCADE
    )

    class Meta:
        verbose_name = _("order send status log")
        verbose_name_plural = _("order send status logs")


class Tag(common_models.AbstractDefaultModel):
    user = models.ForeignKey(
        verbose_name=_("user"), to=user_models.User, on_delete=models.CASCADE
    )
    name = models.CharField(verbose_name=_("name"), max_length=255)

    cards = models.ManyToManyField(
        verbose_name=_("cards"), to=Card, through="CardTag"
    )

    def save(self, *args, **kwargs):
        self.name = self.name.lower()

        return super().save(*args, **kwargs)

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = _("tag")
        verbose_name_plural = _("tags")


class CardTag(common_models.AbstractDefaultModel):
    card = models.ForeignKey(
        verbose_name=_("card"), to=Card, on_delete=models.CASCADE
    )
    tag = models.ForeignKey(
        verbose_name=_("tag"), to=Tag, on_delete=models.CASCADE
    )

    class Meta:
        verbose_name = _("card tag")
        verbose_name_plural = _("card tags")


class Notify(common_models.AbstractDefaultModel):
    user = models.ForeignKey(
        verbose_name=_("user"), to=user_models.User, on_delete=models.CASCADE
    )

    notify_type = models.CharField(
        verbose_name=_("notify type"),
        max_length=255,
        choices=market_choices.NotifyStatusChoices.choices,
    )

    title = models.CharField(
        verbose_name=_("title"), max_length=255, blank=True, null=True
    )
    text = models.TextField(verbose_name=_("text"))

    class Meta:
        verbose_name = _("notify")
        verbose_name_plural = _("notifies")


@deconstructible
class RandomFileName(object):
    def __init__(self, path):
        self.path = path

    def __call__(self, instance, filename):
        extension = os.path.splitext(filename)[1]
        return os.path.join(self.path, f"{uuid4().hex}{extension}")


class Image(common_models.AbstractDefaultModel):
    user = models.ForeignKey(
        verbose_name=_("user"), to=user_models.User, on_delete=models.CASCADE
    )

    title = models.CharField(
        verbose_name=_("title"),
        **common_models.blank_and_null_255,
    )

    file = models.ImageField(
        verbose_name=_("file"),
        upload_to=common_utils.get_file_path,
        blank=True,
        null=True,
    )

    file_url = models.CharField(
        verbose_name=_("file url"),
        blank=True,
        null=True,
    )

    @property
    def url(self):
        if self.file_url:
            return settings.BASE_IMAGE_PROCESSING_URL + urllib.parse.quote(
                self.file_url
            )
        if not self.file:
            return ""

        return f"https://img.paykins.tech/unsafe/rs:fit:400:400:no:0/plain/{urllib.parse.quote(self.file.url)}"  # noqa E501

    def clean(self):
        super().clean()
        if not self.file and not self.file_url:
            raise ValidationError(_("one of file or file_url is required."))

    def __str__(self):
        if self.file:
            return self.file.url

        return ""

    class Meta:
        verbose_name = _("image")
        verbose_name_plural = _("images")


class OrderImage(common_models.AbstractDefaultModel):
    order = models.ForeignKey(
        verbose_name=_("order"), to=Order, on_delete=models.CASCADE
    )
    image = models.ForeignKey(
        verbose_name=_("image"), to=Image, on_delete=models.CASCADE
    )

    def __str__(self):
        if self.image is None:
            return ""
        return str(self.image.url)

    class Meta:
        verbose_name = _("order image")
        verbose_name_plural = _("order images")


class OrderSendImage(common_models.AbstractDefaultModel):
    order = models.ForeignKey(
        verbose_name=_("order"),
        related_name="order_send",
        to=OrderSend,
        on_delete=models.CASCADE,
    )
    image = models.ForeignKey(
        verbose_name=_("image"), to=Image, on_delete=models.CASCADE
    )

    class Meta:
        verbose_name = _("order send image")
        verbose_name_plural = _("order send images")


# we cant use it inside in users models
# because of circular import error from blacklist app
class OutstandingTokenInfo(common_models.AbstractDefaultModel):
    outstanding_token = models.OneToOneField(
        verbose_name=_("outstanding token"),
        to="token_blacklist.OutstandingToken",
        on_delete=models.CASCADE,
    )

    ip = models.GenericIPAddressField(
        null=True, blank=True, verbose_name=_("IP")
    )

    user_agent = models.CharField(null=True, blank=True, max_length=300)

    @property
    def location(self):
        return common_geoip.ip_to_location(self.ip)

    @property
    def location_info(self):
        return common_geoip.ip_to_location_info(self.ip)

    @property
    def browser(self):
        if self.user_agent:
            import user_agents  # late import to avoid import cost

            return user_agents.parse(self.user_agent).browser
        return None

    @property
    def os(self):
        if self.user_agent:
            import user_agents  # late import to avoid import cost

            return user_agents.parse(self.user_agent).os
        return None

    @property
    def device(self):
        if self.user_agent:
            import user_agents  # late import to avoid import cost

            return user_agents.parse(self.user_agent)
        return None

    class Meta:
        verbose_name = _("outstanding token info")
        verbose_name_plural = _("outstanding token infos")
