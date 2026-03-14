from django.contrib import admin
from django.utils.html import mark_safe

from server.apps.acl import permissions as acl_permissions
from server.apps.common import mixins as common_mixins
from server.apps.market import models as market_models


@admin.register(market_models.Bank)
class BankAdmin(common_mixins.ModelAdminMixin, admin.ModelAdmin):
    list_display = ["id", "name", "icon_image"]
    list_editable = ["name"]
    search_fields = ["name"]

    def icon_image(self, obj):
        if obj.icon:
            return mark_safe(
                f'<img src="{obj.icon.url}" width="50" height="50" />'
            )
        return "No Image"

    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["admin", "staff"],
            )
        ],
    }


@admin.register(market_models.Currency)
class CurrencyAdmin(common_mixins.ModelAdminMixin, admin.ModelAdmin):
    list_display = ["name", "code", "is_active"]
    search_fields = ["name"]
    list_editable = ["is_active"]

    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["admin", "staff"],
            )
        ],
    }


@admin.register(market_models.Image)
class ImageAdmin(common_mixins.ModelAdminMixin, admin.ModelAdmin):
    extra = 0
    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["admin", "staff"],
            )
        ],
    }


class OrderImageInline(admin.TabularInline):
    model = market_models.OrderImage
    extra = 0


@admin.register(market_models.Order)
class OrderAdmin(common_mixins.ModelAdminMixin, admin.ModelAdmin):
    inlines = [OrderImageInline]
    list_display = [
        "id",
        "src_user",
        "src_amount",
        "src_currency",
        "dst_user",
        "dst_amount",
        "dst_currency",
        "status",
        "expired_at",
    ]
    # list_editable = ["src_amount"]
    search_fields = [
        "src_user__username",
        "dst_user__username",
        "scr_currency__name",
        "dst_currency__name",
    ]

    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["admin", "staff"],
            )
        ],
    }


@admin.register(market_models.Wallet)
class WalletAdmin(common_mixins.ModelAdminMixin, admin.ModelAdmin):
    list_display = ["id", "user", "currency", "balance"]
    search_fields = ["user__username", "currency__code", "currency__name"]

    _permissions_map = {
        "retrieve": [
            acl_permissions.RolePermissionChecker(
                roles=["admin", "staff"],
            )
        ],
    }


@admin.register(market_models.Card)
class CardAdmin(common_mixins.ModelAdminMixin, admin.ModelAdmin):
    list_display = ["id", "user", "number"]
    search_fields = ["user__username", "number", "bank__name"]

    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["admin", "staff"],
            )
        ],
    }


@admin.register(market_models.Transaction)
class TransactionAdmin(common_mixins.ModelAdminMixin, admin.ModelAdmin):
    list_display = [
        "id",
        "user",
        "amount_before",
        "amount_after",
        "amount",
        "wallet",
        "transaction_type",
        "transaction_operation",
        "operator",
    ]
    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["admin", "staff"],
            )
        ],
    }


@admin.register(market_models.OrderSend)
class OrderSendAdmin(common_mixins.ModelAdminMixin, admin.ModelAdmin):
    list_display = ["id", "user", "currency", "amount", "address"]
    search_fields = ["user__username", "address"]

    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["admin", "staff"],
            )
        ],
    }


@admin.register(
    market_models.CoinTransaction, market_models.InternalCoinTransaction
)
class CoinTransactionAdmin(common_mixins.ModelAdminMixin, admin.ModelAdmin):
    list_display = [
        "id",
        "user",
        "order_send",
        "address",
        "amount",
        "currency",
        "status",
    ]
    search_fields = ["user__username", "order_send__id", "address"]

    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["admin", "staff"],
            )
        ],
    }


@admin.register(market_models.CurrencyRate)
class CurrencyRateAdmin(common_mixins.ModelAdminMixin, admin.ModelAdmin):
    list_display = [
        "id",
        "src_currency",
        "dst_currency",
        "src_scale",
        "dst_scale",
        "src_value_raw",
        "dst_value_raw",
    ]
    search_fields = [
        "src_currency__code",
        "src_currency__name",
        "dst_currency__code",
        "dst_currency__name",
    ]

    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["admin", "staff"],
            )
        ],
    }


@admin.register(market_models.CurrencyRateHistory)
class CurrencyRateHistoryAdmin(common_mixins.ModelAdminMixin, admin.ModelAdmin):
    list_display = [
        "id",
        "currency_rate",
        "created_at",
        "src_value_raw",
        "dst_value_raw",
    ]
    search_fields = [
        "currency_rate__src_currency__code",
        "currency_rate__src_currency__name",
    ]

    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["admin", "staff"],
            )
        ],
    }


@admin.register(market_models.Address)
class AddressAdmin(common_mixins.ModelAdminMixin, admin.ModelAdmin):
    list_display = ["id", "user", "currency", "address", "amount", "is_aml_ban"]
    search_fields = [
        "user__username",
        "currency__code",
        "currency__name",
        "address",
    ]

    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["admin", "staff"],
            )
        ],
    }


# @admin.register(market_models.OutstandingTokenInfo)
# class OutstandingTokenInfoAdmin(
#     common_mixins.ModelAdminMixin, admin.ModelAdmin
# ):
#     list_display = [
#         "id",
#         "outstanding_token",
#         "location",
#         "location_info",
#         "device",
#     ]

#     _permissions_map = {
#         "default": [
#             acl_permissions.RolePermissionChecker(
#                 roles=["admin", "staff"],
#             )
#         ],
#     }
