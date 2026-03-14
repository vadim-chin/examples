import datetime

from constance import config as cfg
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from server.apps.acl import models as acl_models
from server.apps.common import web3 as common_web3
from server.apps.market import choices as market_choices
from server.apps.market import models as market_models
from server.apps.market import services as market_services
from server.apps.market import utils as market_utils


class WalletSerializer(serializers.ModelSerializer):
    crypto_address = serializers.SerializerMethodField()

    @extend_schema_field(serializers.CharField())
    def get_crypto_address(self, obj):
        return obj.crypto_address

    class Meta:
        model = market_models.Wallet
        fields = [
            "id",
            "balance_free",
            "balance_locked",
            "currency",
            "name",
            "balance",
            "created_at",
            "updated_at",
            "crypto_address",
            "recent_income_txid",
        ]


class CurrencySerializer(serializers.ModelSerializer):
    class Meta:
        model = market_models.Currency
        fields = "__all__"


class BankSerializer(serializers.ModelSerializer):
    class Meta:
        model = market_models.Bank
        fields = "__all__"


class CardSerializer(serializers.ModelSerializer):
    bank = BankSerializer(many=False, read_only=True)
    number = serializers.SerializerMethodField()

    @extend_schema_field(serializers.CharField())
    def get_number(self, obj):
        return (
            f"{obj.number[:6]}***{obj.number[-4:]}"
            if obj.number and len(obj.number) >= 10
            else None
        )

    class Meta:
        model = market_models.Card
        fields = "__all__"


class OrderSerializer(serializers.ModelSerializer):
    src_currency = CurrencySerializer(many=False, read_only=True)
    dst_currency = CurrencySerializer(many=False, read_only=True)
    src_card = CardSerializer(many=False, read_only=True)
    dst_card = CardSerializer(many=False, read_only=True)
    src_bank = BankSerializer(many=False, read_only=True)
    orderimage_set = serializers.StringRelatedField(many=True, read_only=True)
    status = serializers.SerializerMethodField()
    rate = serializers.SerializerMethodField()
    dst_amount = serializers.SerializerMethodField()
    src_amount = serializers.SerializerMethodField()

    def get_src_amount(self, obj):
        request = self.context.get("request")
        if (
            request
            and hasattr(request, "user")
            and request.user
            and request.user.roles.has("trader")
        ):
            return str(obj.amount_trader)

        return str(obj.src_amount)

    def get_dst_amount(self, obj):
        request = self.context.get("request")
        if (
            request
            and hasattr(request, "user")
            and request.user
            and request.user.roles.has("trader")
        ):
            if obj.src_currency.is_fiat:
                return str(obj.src_amount)
            else:
                return str(obj.dst_amount)

        return str(obj.dst_amount)

    @extend_schema_field(serializers.DictField())
    def get_rate(self, obj):
        rm = market_services.RateManager(
            src_currency=obj.src_currency, dst_currency=obj.dst_currency
        )
        request = self.context.get("request")
        if not request or not hasattr(request, "user") or not request.user:
            return {}
        if request.user.roles.has("trader"):
            src_scale = rm.trader_rate
        else:
            src_scale = rm.client_rate

        return {
            "src_currency": rm.src_currency.code,
            "src_scale": str(src_scale),
            "src_value": str(src_scale),
            "dst_currency": obj.dst_currency.code,
            "dst_scale": str(src_scale),
            "dst_value": str(src_scale),
        }

    def get_status(self, obj):
        # optimization
        if (
            obj.status == market_choices.OrderStatusChoices.EXPIRED
            or obj.expired_at is None
        ):
            return obj.status

        if not obj.src_currency.is_fiat:
            return obj.status

        current_time = market_utils.current_time()
        if (
            obj.status
            in [
                market_choices.OrderStatusChoices.PROCESSING,
                market_choices.OrderStatusChoices.PAID,
            ]
            and current_time > obj.expired_at
        ):
            return market_choices.OrderStatusChoices.EXPIRED

        return obj.status

    class Meta:
        model = market_models.Order
        exclude = [
            "amount_provider",
            "amount_provider_fee",
            "amount_trader",
            "dst_personal_id",
            "dst_user",
            "dst_wallet",
            "is_active",
            "src_wallet",
            "status_description",
        ]


class OrderCSVSerializer(serializers.ModelSerializer):
    class Meta:
        model = market_models.Order
        # TODO: add only required fields
        fields = "__all__"


class TransactionCSVSerializer(serializers.ModelSerializer):
    class Meta:
        model = market_models.Transaction
        # TODO: add only required fields
        fields = "__all__"


class CoinTransactionSVSSerializer(serializers.ModelSerializer):
    class Meta:
        model = market_models.CoinTransaction
        # TODO: add only required fields
        fields = "__all__"


class OrderCreateSerializer(serializers.ModelSerializer):
    src_user = serializers.HiddenField(default=serializers.CurrentUserDefault())
    is_any_bank = serializers.BooleanField(default=False)
    # src_amount = serializers.CharField()
    # src_personal_id = serializers.CharField(required=False)
    # dst_personal_id = serializers.CharField(required=False)

    def create(self, validated_data):
        validated_data.pop("is_any_bank", None)
        return super().create(validated_data)

    def validate(self, attrs):
        if attrs.get("src_currency") == attrs.get("dst_currency"):
            raise serializers.ValidationError(
                "src_currency and dst_currency must be different"
            )

        rate = market_utils.rate(
            src_currency_id=attrs["src_currency"].pk,
            dst_currency_id=attrs["dst_currency"].pk,
        )

        if rate is None:
            raise serializers.ValidationError("rate not found")

        self._rate = rate

        if not attrs.get("src_personal_id", "").strip():
            attrs["src_personal_id"] = None

        if not attrs.get("dst_personal_id", "").strip():
            attrs["dst_personal_id"] = None

        if attrs.get("src_user") and attrs.get("src_personal_id") is not None:
            if market_models.Order.objects.filter(
                src_user=attrs["src_user"],
                src_personal_id=attrs["src_personal_id"],
            ).exists():
                raise serializers.ValidationError(
                    _(
                        "the combination of src_user and src_personal_id must be unique."  # noqa: E501
                    )
                )

        if attrs.get("dst_user") and attrs.get("dst_personal_id") is not None:
            if market_models.Order.objects.filter(
                dst_user=attrs["dst_user"],
                dst_personal_id=attrs["dst_personal_id"],
            ).exists():
                raise serializers.ValidationError(
                    _(
                        "the combination of dst_user and dst_personal_id must be unique."  # noqa: E501
                    )
                )

        src_amount = attrs.get("src_amount")
        if src_amount is not None:
            max_digits = 10
            if len(str(src_amount).replace(".", "")) > max_digits:
                raise serializers.ValidationError(_("wrong digit amount"))

        return super().validate(attrs)

    class Meta:
        model = market_models.Order
        fields = [
            "id",
            "src_country",
            "src_user",
            "src_amount",
            "src_currency",
            "src_personal_id",
            "src_card_number",
            "src_is_sbp",
            "src_phone",
            "src_bank",
            "dst_amount",
            "dst_currency",
            "dst_personal_id",
            "created_at",
            "updated_at",
            "status",
            "is_any_bank",
        ]
        read_only_fields = [
            "status",
            "src_user",
            "created_at",
            "updated_at",
        ]


class OrderStatusUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = market_models.Order
        fields = [
            "id",
            "status",
            "updated_at",
        ]


class OrderDstAmountExactUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = market_models.Order
        fields = [
            "id",
            "dst_amount",
            "updated_at",
        ]


class OrderSrcAmountExactUpdateSerializer(serializers.ModelSerializer):
    images = serializers.ListField(
        child=serializers.IntegerField(), required=False
    )

    class Meta:
        model = market_models.Order
        fields = [
            "id",
            "src_amount",
            "updated_at",
            "images",
        ]


class OrderChekingRecipeSerializer(serializers.Serializer):
    images = serializers.ListField(child=serializers.IntegerField())


class WalletCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = market_models.Wallet
        fields = [
            "id",
            "address",
            "name",
            "currency",
            "created_at",
            "updated_at",
        ]


class WalletAmountUpdateByStaffSerializer(serializers.ModelSerializer):
    amount = serializers.DecimalField(max_digits=10, decimal_places=2)

    class Meta:
        model = market_models.Wallet
        fields = [
            "id",
            "amount",
        ]


class OrderSendSerializer(serializers.ModelSerializer):
    user = serializers.HiddenField(default=serializers.CurrentUserDefault())
    address = serializers.CharField()
    tx_link = serializers.SerializerMethodField()
    crypto_address = serializers.SerializerMethodField()

    @extend_schema_field(serializers.CharField())
    def get_crypto_address(self, obj):
        return obj.crypto_address

    @extend_schema_field(serializers.CharField())
    def get_tx_link(self, obj):
        return obj.tx_link

    def validate(self, attrs):
        attrs = super().validate(attrs)
        Manager = common_web3.managers.get(attrs["currency"].code.lower())

        if not Manager.validate_address(attrs["address"]):
            raise serializers.ValidationError(_("invalid address"))

        if market_models.Address.objects.filter(
            address=attrs["address"], is_external=False
        ).exists():
            raise serializers.ValidationError(_("address is not external"))

        if attrs["currency"].code.lower() == "usdt":
            min_amount = cfg.CLIENT_MIN_WITHDRAWAL_AMOUNT_USDT

            if attrs["amount"] < min_amount:
                raise serializers.ValidationError(
                    _(
                        "min amount is %(min_amount)s %(currency)s"
                        % {
                            "min_amount": min_amount,
                            "currency": attrs["currency"],
                        }
                    ),
                )

        return attrs

    class Meta:
        model = market_models.OrderSend
        fields = [
            "id",
            "user",
            "currency",
            "amount",
            "pid",
            "address",
            "transfer_status",
            "transfer_status_description",
            "created_at",
            "updated_at",
            "txid",
            "tx_link",
            "status",
            "crypto_address",
        ]
        read_only_fields = [
            "user",
            "transfer_status",
            "transfer_status_description",
            "created_at",
            "updated_at",
            "txid",
            "tx_link",
            "status",
            "crypto_address",
        ]


class OrderSendCSVSerializer(serializers.ModelSerializer):
    class Meta:
        model = market_models.OrderSend
        # TODO: add only required fields
        fields = "__all__"


class StatSerializer(serializers.Serializer):
    status = serializers.CharField()
    count = serializers.IntegerField()


class ImageSerializer(serializers.ModelSerializer):
    user = serializers.HiddenField(default=serializers.CurrentUserDefault())

    class Meta:
        model = market_models.Image
        fields = ["id", "title", "file", "user", "file_url"]
        read_only_fields = ["user"]


class TransactionSerializer(serializers.ModelSerializer):
    src_currency = serializers.CharField(
        source="order.src_currency.code", read_only=True
    )
    dst_currency = serializers.CharField(
        source="order.dst_currency.code", read_only=True
    )

    class Meta:
        model = market_models.Transaction
        fields = "__all__"


class CardCreateSerializer(serializers.ModelSerializer):
    user = serializers.HiddenField(default=serializers.CurrentUserDefault())

    def validate(self, attrs):
        if "number" in attrs:
            attrs["bank"] = market_utils.get_bank_by_bin(
                attrs["number"], is_raise_unknown=True
            )
        return super().validate(attrs)

    class Meta:
        model = market_models.Card
        fields = "__all__"


class CardSerializer(serializers.ModelSerializer):
    bank = BankSerializer(many=False, read_only=True)

    class Meta:
        model = market_models.Card
        fields = "__all__"


class CardUpdateSerializer(serializers.ModelSerializer):
    user = serializers.HiddenField(default=serializers.CurrentUserDefault())

    class Meta:
        model = market_models.Card
        exclude = ["phone_number", "number"]


class ViewCardStatSerializer(serializers.ModelSerializer):
    # order_count = serializers.IntegerField()
    class Meta:
        model = market_models.ViewCardStat
        fields = [
            "id",
            "order_count",
            "day_sum",
            "number",
            "fio",
            "phone_number",
            "currency_id",
            "user_id",
            "current_amount",
            "limit_amount",
            "limit_amount_24h",
            "limit_qty_24h",
            "current_qty_24h",
            "limit_amount_contract",
            "is_limit_amount_24h",
            "bank",
            "frozen_sum",
            "description",
            "is_published",
            # "max_daily_transaction_limit",
        ]


class CoinTransactionSerializer(serializers.ModelSerializer):
    tx_link = serializers.SerializerMethodField()
    crypto_address = serializers.SerializerMethodField()

    @extend_schema_field(serializers.CharField())
    def get_crypto_address(self, obj):
        return obj.crypto_address

    @extend_schema_field(serializers.CharField())
    def get_tx_link(self, obj):
        return obj.tx_link

    class Meta:
        model = market_models.CoinTransaction
        fields = [
            "id",
            "address",
            "amount",
            "txid",
            "tx_link",
            "created_at",
            "status",
            "currency",
            "crypto_address",
            "completed_at",
        ]


class CurrencyRateSerializer(serializers.ModelSerializer):
    src_value = serializers.CharField()
    dst_value = serializers.CharField()

    user_value = serializers.SerializerMethodField()
    user_fee = serializers.SerializerMethodField()

    def _get_user_info(self):
        user = self.context["request"].user

        if not user.is_authenticated:
            return None, None

        is_trader = acl_models.UserRole.objects.filter(
            user=user, role__slug="trader"
        ).exists()

        return user, is_trader

    @extend_schema_field(serializers.CharField())
    def get_user_fee(self, obj):
        user, is_trader = self._get_user_info()

        if not user:
            return "---"

        rm = market_services.RateManager(rate=obj)

        if is_trader:
            return str(rm.trader_fee)

        return str(rm.client_fee)

    @extend_schema_field(serializers.CharField())
    def get_user_value(self, obj):
        # fiat value for client
        user, is_trader = self._get_user_info()
        if not user:
            return "---"

        rm = market_services.RateManager(rate=obj)

        if is_trader:
            return str(rm.trader_rate)

        return str(rm.client_rate)

    class Meta:
        model = market_models.CurrencyRate
        fields = "__all__"


class MobileCardSerializer(serializers.ModelSerializer):
    bank = BankSerializer(many=False, read_only=True)

    class Meta:
        model = market_models.MobileCard
        fields = "__all__"


class MobileCardCreateSerializer(serializers.ModelSerializer):
    user = serializers.HiddenField(default=serializers.CurrentUserDefault())

    class Meta:
        model = market_models.MobileCard
        fields = "__all__"


class UserLimitsSerializer(serializers.Serializer):
    trading_limits = serializers.SerializerMethodField()

    @extend_schema_field(
        {
            "type": "object",
            "additionalProperties": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "limit_amount": {
                            "type": "number",
                            "format": "float",
                            "description": "Single transaction limit",
                        },
                        "limit_amount_contract": {
                            "type": "number",
                            "format": "float",
                            "description": "Contract limit per order",
                        },
                        "limit_amount_24h": {
                            "type": "number",
                            "format": "float",
                            "description": "24-hour amount limit",
                        },
                        "limit_qty_24h": {
                            "type": "integer",
                            "description": "24-hour quantity limit",
                        },
                        "remaining_amount_24h": {
                            "type": "number",
                            "format": "float",
                            "description": "Remaining 24h amount",
                        },
                        "remaining_qty_24h": {
                            "type": "integer",
                            "description": "Remaining 24h quantity",
                        },
                    },
                    "required": [
                        "limit_amount",
                        "limit_amount_contract",
                        "limit_amount_24h",
                        "limit_qty_24h",
                        "remaining_amount_24h",
                        "remaining_qty_24h",
                    ],
                },
            },
            "description": "Trading limits grouped by currency code",
        }
    )
    def get_trading_limits(self, obj):  # noqa: ARG002
        user = self.context["request"].user
        limits = {}

        # Get user's cards and their limits
        user_cards = market_models.Card.objects.filter(
            user=user, is_published=True
        )
        for card in user_cards:
            currency_code = card.currency.code
            if currency_code not in limits:
                limits[currency_code] = []

            card_data = {
                "limit_amount": float(card.limit_amount),
                "limit_amount_contract": float(card.limit_amount_contract),
                "limit_amount_24h": float(card.limit_amount_24h),
                "limit_qty_24h": card.limit_qty_24h,
            }

            # Get current usage for today (with date boundary tolerance)
            today = datetime.date.today()
            yesterday = today - datetime.timedelta(days=1)
            tomorrow = today + datetime.timedelta(days=1)
            current_limit = market_models.CardCurrentLimit.objects.filter(
                card=card, date__in=[yesterday, today, tomorrow]
            ).first()

            if current_limit:
                card_data["remaining_amount_24h"] = float(
                    current_limit.amount_24h
                )
                card_data["remaining_qty_24h"] = current_limit.qty_24h
            else:
                card_data["remaining_amount_24h"] = float(card.limit_amount_24h)
                card_data["remaining_qty_24h"] = card.limit_qty_24h

            limits[currency_code].append(card_data)

        return limits
