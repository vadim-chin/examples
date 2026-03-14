import datetime

# from django_filters import BaseInFilter
from django_filters import rest_framework as filters

from server.apps.market import models as market_models


class OrderBaseFilter(filters.FilterSet):
    created_at_gte = filters.DateFilter(
        field_name="created_at", lookup_expr="gte"
    )
    created_at_lte = filters.DateFilter(
        field_name="created_at",
        lookup_expr="lte",
        method="filter_created_at_lte",
    )

    def filter_created_at_lte(self, queryset, name, value):
        if not value:
            return queryset
        end_of_day = datetime.time(23, 59, 59)

        datetime_combined = datetime.datetime.combine(value, end_of_day)

        return queryset.filter(
            created_at__lte=datetime_combined,
        )


class OrderFilter(OrderBaseFilter):
    status = filters.BaseInFilter(field_name="status", lookup_expr="in")

    dst_amount_lte = filters.NumberFilter(
        field_name="dst_amount", lookup_expr="lte"
    )

    dst_amount_gte = filters.NumberFilter(
        field_name="dst_amount", lookup_expr="gte"
    )

    src_amount_lte = filters.NumberFilter(
        field_name="src_amount", lookup_expr="lte"
    )

    src_amount_gte = filters.NumberFilter(
        field_name="src_amount", lookup_expr="gte"
    )

    # src bank set by order, but dst bank is set by card
    dst_bank = filters.BaseInFilter(field_name="dst_card__bank_id")

    class Meta:
        model = market_models.Order
        fields = "__all__"


class OrderSendFilter(OrderBaseFilter):
    transfer_status__in = filters.BaseInFilter(
        field_name="status", lookup_expr="in"
    )

    class Meta:
        model = market_models.OrderSend
        fields = "__all__"


class TransactionFilter(filters.FilterSet):
    transaction_operation = filters.BaseInFilter(
        field_name="transaction_operation", lookup_expr="in"
    )

    amount_lte = filters.NumberFilter(field_name="amount", lookup_expr="lte")

    amount_gte = filters.NumberFilter(field_name="amount", lookup_expr="gte")

    class Meta:
        model = market_models.Transaction
        fields = "__all__"
        exclude = ["extra_data"]


class CardStatFilter(filters.FilterSet):
    current_amount_lte = filters.NumberFilter(
        field_name="current_amount", lookup_expr="lte"
    )
    current_amount_gte = filters.NumberFilter(
        field_name="current_amount", lookup_expr="gte"
    )

    bank_id = filters.BaseInFilter(field_name="bank_id", lookup_expr="in")

    class Meta:
        model = market_models.ViewCardStat
        fields = "__all__"


class CoinTransactionFilter(filters.FilterSet):
    status = filters.BaseInFilter(field_name="status", lookup_expr="in")

    amount_lte = filters.NumberFilter(field_name="amount", lookup_expr="lte")

    amount_gte = filters.NumberFilter(field_name="amount", lookup_expr="gte")

    created_at_gte = filters.DateFilter(
        field_name="created_at", lookup_expr="gte"
    )
    created_at_lte = filters.DateFilter(
        field_name="created_at",
        lookup_expr="lte",
    )

    class Meta:
        model = market_models.CoinTransaction
        fields = "__all__"
        exclude = ["data"]
