import datetime
import logging

import requests
from django.db import transaction
from django.db.models import Count, Q
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema
from rest_framework import decorators
from rest_framework import exceptions as drf_exceptions
from rest_framework import response, status
from rest_framework import viewsets as drf_viewsets

from server.apps.acl import models as acl_models
from server.apps.acl import permissions as acl_permissions
from server.apps.common import drf as common_drf
from server.apps.common import mixins as common_mixins
from server.apps.common import renderers as common_renderers
from server.apps.common.services import notification_manager
from server.apps.market import choices as market_choices
from server.apps.market import filters as market_filters
from server.apps.market import models as market_models
from server.apps.market import services as market_services
from server.apps.market.serializers import v1 as market_serializers
from server.settings.components import config

logger = logging.getLogger(__name__)

notification_manager = notification_manager.NotificationManager()


class WalletViewSet(
    common_drf.dynamic_viewset(
        market_models.Wallet,
        base_model_viewset=drf_viewsets.ReadOnlyModelViewSet,
    )
):
    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["self"],
            ),
        ],
        "update_amount_by_staff": [
            acl_permissions.RolePermissionChecker(
                roles=["staff", "admin"],
            )
        ],
    }

    serializer_class = market_serializers.WalletSerializer
    _serializers_map = {
        "default": market_serializers.WalletSerializer,
        "create": market_serializers.WalletCreateSerializer,
        "update_amount_by_staff": market_serializers.WalletAmountUpdateByStaffSerializer,  # noqa
    }

    def get_queryset(self):
        if self.action == "update_amount_by_staff":
            return market_models.Wallet.objects.all()

        return market_models.Wallet.objects.filter(user=self.request.user)

    # TODO: test
    @extend_schema(
        request=market_serializers.WalletSerializer,
    )
    @decorators.action(methods=["post"], detail=True)
    def generate_new_address(self, request, *args, **kwargs):
        wallet = self.get_object()
        if wallet.currency.code != "usdt":
            raise drf_exceptions.ValidationError(_("currency not supported"))

        # TODO: check if there are transactions for this wallet
        if not market_models.CoinTransaction.objects.filter(
            address=wallet.address
        ).exists():
            raise drf_exceptions.ValidationError(
                _(
                    "cannot generate a new address: no transactions associated with the current address."  # noqa: E501
                )
            )

        try:
            wallet.generate_address()
            return response.Response(
                market_serializers.WalletSerializer(wallet).data
            )
        except Exception as e:
            raise drf_exceptions.ValidationError(str(e))

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated_data = serializer.validated_data

        currency = validated_data.get("currency")
        wallet_name = validated_data.get("name", None)

        wallet, created = market_models.Wallet.get_or_create_by_currency(
            user=request.user, currency=currency, wallet_name=wallet_name
        )

        return response.Response(
            market_serializers.WalletSerializer(wallet).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @extend_schema(
        request=market_serializers.WalletAmountUpdateByStaffSerializer,
    )
    @decorators.action(methods=["post"], detail=True)
    def update_amount_by_staff(self, request, *args, **kwargs):
        wallet = self.get_object()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        market_services.wallet_amount_update_by_staff(
            request.user, wallet, serializer.validated_data["amount"]
        )

        wallet.refresh_from_db()

        return response.Response(
            market_serializers.WalletSerializer(wallet).data
        )


# TODO: add company amount calculation for order
class OrderViewSet(
    common_drf.dynamic_viewset(
        market_models.Order,
        base_model_viewset=drf_viewsets.ReadOnlyModelViewSet,
    )
):
    filterset_class = market_filters.OrderFilter
    search_fields = [
        "id",
        "status",
        "created_at",
        "src_card__number",
        "dst_card__number",
        "src_bank__name",
        "src_amount",
        "dst_amount",
        "src_phone",
    ]

    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["self"],
            )
        ],
        "trader_auto_payment_confirm": [
            acl_permissions.RolePermissionChecker(
                roles=["trader"],
                tokens=["permanent"],
            )
        ],
        "trader_dst_amount_exact_update": [
            acl_permissions.RolePermissionChecker(roles=["trader"])
        ],
    }

    _serializers_map = {
        "default": market_serializers.OrderSerializer,
        "create": market_serializers.OrderCreateSerializer,
        "payment_confirm": market_serializers.OrderStatusUpdateSerializer,
        "status_update": market_serializers.OrderStatusUpdateSerializer,
        "csv_export": market_serializers.OrderCSVSerializer,
        "trader_src_amount_exact_update": (
            market_serializers.OrderSrcAmountExactUpdateSerializer
        ),
        "client_src_amount_exact_update": (
            market_serializers.OrderSrcAmountExactUpdateSerializer
        ),
        "client_checking_recipe": (
            market_serializers.OrderChekingRecipeSerializer
        ),
    }

    def get_queryset(self):
        self._is_trader = acl_models.UserRole.objects.filter(
            user=self.request.user, role__slug="trader"
        ).exists()
        flt = Q()

        is_staff = acl_models.UserRole.objects.filter(
            user=self.request.user, role__slug__in=["staff", "admin"]
        ).exists()

        if not is_staff:
            if self._is_trader:
                flt |= Q(dst_user=self.request.user) | Q(dst_user__isnull=True)

            else:
                flt |= Q(src_user=self.request.user)

        return (
            market_models.Order.objects.filter(flt)
            .select_related(
                "src_currency",
                "src_wallet",
                "src_card",
                "dst_currency",
                "dst_wallet",
                "dst_card",
            )
            .order_by("-created_at")
        )

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(
            data=request.data,
        )
        serializer.is_valid(raise_exception=True)

        data = serializer.validated_data

        with transaction.atomic():
            order_data = market_services.order_create(data, request.user)
            order = market_models.Order.objects.create(**order_data)

        # for freeze we need created order
        # TODO: move to validate
        if order.src_currency.is_fiat:
            order.dst_wallet.freezing_balance_refresh(
                order.src_currency.is_fiat
            )
        else:
            order.src_wallet.freezing_balance_refresh(
                order.src_currency.is_fiat
            )

        return response.Response(
            market_serializers.OrderSerializer(
                order, context={"request": request}
            ).data
        )

    @decorators.action(methods=["patch"], detail=True)
    def status_update(self, request, *args, **kwargs):
        order = self.get_object()

        serializer = self.get_serializer(order, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        data = serializer.validated_data

        if (
            data["status"]
            == market_choices.OrderStatusChoices.CLIENT_RECALCULATED
            or data["status"]
            == market_choices.OrderStatusChoices.TRADER_RECALCULATED
        ):
            raise drf_exceptions.ValidationError(
                _(
                    "invalid status, use client_src_amount_exact_update or trader_src_amount_exact_update"  # noqa
                )
            )

        if data["status"] == market_choices.OrderStatusChoices.CHECKING_RECIPE:
            raise drf_exceptions.ValidationError(
                _("invalid status, use client-checking-recipe")
            )

        # order = self._status_update(order, data["status"])
        order = market_services.order_status_update(
            order, self._is_trader, data["status"], user=request.user
        )

        return response.Response(
            market_serializers.OrderSerializer(
                order, context={"request": request}
            ).data
        )

    @decorators.action(methods=["patch"], detail=True)
    def client_src_amount_exact_update(self, request, *args, **kwargs):
        order = self.get_object()
        serializer = self.get_serializer(order, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        if order.src_currency.is_fiat and order.dst_card:
            constraints = market_models.Order.trader_card_amount_constraint_gen(
                order.dst_card_id, serializer.validated_data["src_amount"]
            )

            if market_models.Order.objects.filter(
                trader_card_amount_constraint=constraints
            ).exists():
                raise drf_exceptions.ValidationError(
                    _("amount constraint violation")
                )

        with transaction.atomic():
            status = (
                market_choices.OrderStatusChoices.TRADER_RECALCULATED
                if self._is_trader
                else market_choices.OrderStatusChoices.CLIENT_RECALCULATED
            )
            order = market_services.order_status_update(
                order,
                self._is_trader,
                status=status,
            )
            try:
                order.src_amount_old = order.src_amount
                order.src_amount = serializer.validated_data["src_amount"]
                order.save(update_fields=["src_amount", "src_amount_old"])

                image_ids = serializer.validated_data.get("images", [])
                if image_ids:
                    for image in market_models.Image.objects.filter(
                        id__in=image_ids, user=request.user
                    ):
                        market_models.OrderImage.objects.create(
                            order=order,
                            image=image,
                        )

            except Exception as e:
                logger.error(str(e))
                transaction.get_connection().set_rollback(True)

        return response.Response(
            market_serializers.OrderSerializer(
                order, context={"request": request}
            ).data
        )

    @decorators.action(methods=["patch"], detail=True)
    def client_checking_recipe(self, request, *args, **kwargs):
        order = self.get_object()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        with transaction.atomic():
            # TODO: move logic to service
            order = market_services.order_status_update(
                order,
                self._is_trader,
                market_choices.OrderStatusChoices.CHECKING_RECIPE,
            )

            try:
                # if serializer.validated_data.get("src_amount"):
                #     order.src_amount_old = order.src_amount
                #     order.src_amount = serializer.validated_data["src_amount"]
                #     order.save(update_fields=["src_amount", "src_amount_old"])
                image_ids = serializer.validated_data.get("images", [])
                if len(image_ids) == 0:
                    raise drf_exceptions.ValidationError(
                        _("images field is required")
                    )

                for image in market_models.Image.objects.filter(
                    id__in=image_ids, user=request.user
                ):
                    market_models.OrderImage.objects.create(
                        order=order,
                        image=image,
                    )

            except Exception as e:
                logger.error(str(e))
                transaction.get_connection().set_rollback(True)

        return response.Response(
            market_serializers.OrderSerializer(
                order, context={"request": request}
            ).data
        )

    # TODO: deprecated, moved to client_src_amount_exact_update
    @decorators.action(methods=["patch"], detail=True)
    def trader_src_amount_exact_update(self, request, *args, **kwargs):
        return self.client_src_amount_exact_update(request, *args, **kwargs)

    @extend_schema(
        parameters=[], responses=market_serializers.StatSerializer(many=True)
    )
    @decorators.action(
        methods=["get"],
        detail=False,
        # filter_backends=[],
        pagination_class=None,
    )
    def stat(self, request, *args, **kwargs):
        queryset = (
            self.filter_queryset(self.get_queryset())
            .values("status")
            .annotate(
                count=Count("status"),
            )
            .order_by()
        )

        serializer = market_serializers.StatSerializer(queryset, many=True)
        return response.Response(serializer.data)

    @extend_schema(
        responses=market_serializers.OrderCSVSerializer(many=True),
    )
    @decorators.action(
        methods=["get"],
        detail=False,
        pagination_class=None,
        renderer_classes=[common_renderers.CSVRenderer],
    )
    def csv_export(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)


class OrderSendViewSet(
    common_drf.dynamic_viewset(
        market_models.OrderSend,
        base_model_viewset=drf_viewsets.ReadOnlyModelViewSet,
    ),
):
    serializer_class = market_serializers.OrderSendSerializer
    filterset_class = market_filters.OrderSendFilter
    search_fields = [
        "id",
        "user__username",
        "currency__code",
        "address",
        "pid",
        "transfer_status",
    ]
    _permissions_map = {
        "default": [
            # only client can withdraw money
            acl_permissions.RolePermissionChecker(
                roles=["client"],
            )
        ]
    }

    def get_queryset(self):
        return market_models.OrderSend.objects.filter(user=self.request.user)

    @extend_schema(
        parameters=[], responses=market_serializers.StatSerializer(many=True)
    )
    @decorators.action(
        methods=["get"],
        detail=False,
        pagination_class=None,
    )
    def stat(self, request, *args, **kwargs):
        queryset = (
            self.filter_queryset(self.get_queryset())
            .extra(select={"status": "transfer_status"})
            .values("status")
            .annotate(
                count=Count("transfer_status"),
            )
        )

        serializer = market_serializers.StatSerializer(queryset, many=True)
        return response.Response(serializer.data)

    @extend_schema(
        responses=market_serializers.OrderSendCSVSerializer(many=True),
    )
    @decorators.action(
        methods=["get"],
        detail=False,
        pagination_class=None,
        renderer_classes=[common_renderers.CSVRenderer],
    )
    def csv_export(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    def get_success_headers(self, data):
        try:
            return {"Location": str(data["url"])}
        except (TypeError, KeyError):
            return {}

    def create(self, request, *args, **kwargs):
        serializer = self.serializer_class(
            data=request.data, context={"request": request}
        )

        serializer.is_valid(raise_exception=True)

        wallet = market_models.Wallet.objects.filter(
            user=request.user,
            currency=serializer.validated_data["currency"],
            balance__gte=serializer.validated_data["amount"],
        ).first()

        address_str = serializer.validated_data.get("address")

        (address, is_created) = market_models.Address.objects.get_or_create(
            currency=serializer.validated_data["currency"],
            address=address_str,
            is_external=True,
        )

        if address.is_aml_ban:
            raise drf_exceptions.ValidationError(_("AML banned address"))

        if not wallet:
            raise drf_exceptions.ValidationError(_("not enough money"))

        with transaction.atomic():
            wallet = market_models.Wallet.objects.select_for_update().get(
                pk=wallet.pk,
                balance__gte=serializer.validated_data["amount"],
            )

            # fast operation (add task to queue), so we can
            # use select_for_update and block until we get the lock
            # start withdraw process

            instance = serializer.save(
                user=request.user, address=address, wallet=wallet
            )
            data = {
                "order_id": instance.id,
                "user_id": serializer.validated_data["user"].id,
                "currency": serializer.validated_data["currency"].code,
                "amount": str(serializer.validated_data["amount"]),
                "target_address": address.address,
            }

            res = requests.post(
                config("PAYKINS_TEMPORAL_API") + "/withdraw",
                headers={
                    "Authorization": "Bearer "
                    + config("PAYKINS_TEMPORAL_API_KEY")
                },
                json=data,
            )

            if res.status_code != 200:
                raise drf_exceptions.ValidationError(
                    {"non_field_errors": res.json()}
                )

            headers = self.get_success_headers(serializer.validated_data)
            return response.Response(
                serializer.data, status=status.HTTP_201_CREATED, headers=headers
            )


class CardViewSet(
    common_drf.dynamic_viewset(
        market_models.Card,
    )
):
    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["self"],
                tokens=["access", "refresh", "permanent"],
            )
        ],
        "delete": [
            acl_permissions.RolePermissionChecker(
                roles=["admin", "staff", "self"],
                tokens=["access", "refresh", "permanent"],
            ),
        ],
        "stat": [acl_permissions.RolePermissionChecker(roles=["self"])],
    }

    _serializers_map = {
        "stat": market_serializers.ViewCardStatSerializer,
        "default": market_serializers.CardCreateSerializer,
        "list": market_serializers.CardSerializer,
        "update": market_serializers.CardUpdateSerializer,
    }

    _filterset_classes = {
        "stat": market_filters.CardStatFilter,
    }

    search_fields = [
        "id",
        "user__username",
        "number",
        "currency__code",
        "fio",
        "phone_number",
    ]

    def get_queryset(self):
        if self.action == "stat":
            return market_models.ViewCardStat.objects.filter(
                user=self.request.user
            ).order_by("-id")

        return market_models.Card.objects.filter(user=self.request.user)

    @extend_schema(
        responses=market_serializers.ViewCardStatSerializer(many=True),
    )
    @decorators.action(
        methods=["get"],
        detail=False,
    )
    def stat(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @decorators.action(
        methods=["post"],
        detail=True,
    )
    def mass_delete(self, request, *args, **kwargs):
        market_models.Card.objects.filter(
            user=request.user, id__in=request.data["ids"]
        ).delete()
        return response.Response(status=204)

    @decorators.action(
        methods=["post"],
        detail=True,
    )
    def limits_reset(self, request, *args, **kwargs):
        card = self.get_object()

        market_models.CardCurrentLimit.objects.filter(
            card=card, date=datetime.date.today()
        ).delete()

        card.current_amount = 0

        card.save(update_fields=["current_amount"])

        return response.Response(status=200)

    def destroy(self, request, *args, **kwargs):
        card = self.get_object()
        card.is_active = False
        safe_delete_prefix = f"deleted_{card.id}_"
        card.number = safe_delete_prefix + card.number
        card.save(update_fields=["is_active", "number"])
        return response.Response(status=204)


class MobileCardViewSet(
    common_drf.dynamic_viewset(
        market_models.MobileCard,
    )
):
    _serializers_map = {
        "default": market_serializers.MobileCardSerializer,
        "create": market_serializers.MobileCardCreateSerializer,
        "update": market_serializers.MobileCardCreateSerializer,
    }

    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["self"],
                tokens=["access", "refresh", "permanent"],
            )
        ]
    }

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        instance = serializer.instance

        serializer = market_serializers.MobileCardSerializer(
            instance,
            context={"request": request},
        )
        headers = self.get_success_headers(serializer.data)

        return response.Response(
            serializer.data, status=status.HTTP_201_CREATED, headers=headers
        )

    def update(self, request, *args, **kwargs):
        super().update(request, *args, **kwargs)
        instance = self.get_object()

        serializer = market_serializers.MobileCardSerializer(
            instance,
            context={"request": request},
        )
        headers = self.get_success_headers(serializer.data)
        return response.Response(
            serializer.data, status=status.HTTP_200_OK, headers=headers
        )

    def get_queryset(self):
        return super().get_queryset().filter(user=self.request.user)


class BankViewSet(
    common_drf.dynamic_viewset(
        market_models.Bank,
        base_class_name="DynamicBankSerializer",
        base_model_viewset=drf_viewsets.ReadOnlyModelViewSet,
    )
):
    filterset_fields = ["is_sbp", "is_standard"]
    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["self"],
                tokens=["access", "refresh", "permanent"],
            )
        ]
    }

    def get_queryset(self):
        return market_models.Bank.objects.exclude(id="unknown")


class CurrencyViewSet(
    common_drf.dynamic_viewset(
        market_models.Currency,
        base_model_viewset=drf_viewsets.ReadOnlyModelViewSet,
    )
):
    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["self"],
            )
        ]
    }


class CurrencyRateViewSet(
    common_drf.dynamic_viewset(
        market_models.CurrencyRate,
        base_model_viewset=drf_viewsets.ReadOnlyModelViewSet,
    )
):
    serializer_class = market_serializers.CurrencyRateSerializer
    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["self"],
            )
        ]
    }


class TransactionViewSet(
    common_drf.dynamic_viewset(
        market_models.Transaction,
        base_model_viewset=drf_viewsets.ReadOnlyModelViewSet,
    )
):
    filterset_class = market_filters.TransactionFilter

    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["self"],
            )
        ]
    }

    _serializers_map = {
        "default": market_serializers.TransactionSerializer,
    }
    search_fields = [
        "id",
        "user__username",
        "order__id",
        "order__src_user__username",
        "order__dst_user__username",
        "order__src_card__number",
        "order__dst_card__number",
        "order__src_wallet__address__address",
        "order__dst_wallet__address__address",
        "comment",
    ]

    def get_queryset(self):
        return market_models.Transaction.objects.select_related(
            "order", "order__src_currency", "order__dst_currency"
        ).filter(user=self.request.user)

    @extend_schema(
        responses=market_serializers.TransactionCSVSerializer(many=True),
    )
    @decorators.action(
        methods=["get"],
        detail=False,
        pagination_class=None,
        renderer_classes=[common_renderers.CSVRenderer],
    )
    def csv_export(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)


class TagViewSet(common_drf.dynamic_viewset(market_models.Tag)):
    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["self"],
            )
        ]
    }

    def get_queryset(self):
        return market_models.Tag.objects.filter(user=self.request.user)

    @decorators.action(methods=["post"], detail=True)
    def card_add(self, request, *args, **kwargs):
        instance = self.get_object()
        card = market_models.Card.objects.get(
            pk=request.data["card_id"], user=request.user
        )
        # one card can have only one tag,
        # but we don't use constraints
        # for future upgrades: card can have many tags
        instance.cards.remove(card)
        instance.cards.add(card)

        return response.Response(status=200)

    @decorators.action(methods=["post"], detail=True)
    def card_remove(self, request, *args, **kwargs):
        instance = self.get_object()
        card = market_models.Card.objects.get(
            pk=request.data["card_id"], user=request.user
        )
        instance.cards.remove(card)

        return response.Response(status=200)


class ImageViewSet(
    common_drf.dynamic_viewset(market_models.Image),
):
    filterset_fields = ["title"]

    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["self"],
            )
        ]
    }

    serializer_class = market_serializers.ImageSerializer

    def get_queryset(self):
        return market_models.Image.objects.filter(user=self.request.user)

    @decorators.action(methods=["post"], detail=False)
    def upload_image(self, request, *args, **kwargs):
        file_url = request.data.get("file_url")
        if file_url:
            image = market_models.Image.objects.create(
                user=request.user,
                title=request.data.get("title") or "external",
                file_url=file_url,
                file=None,
            )
        else:
            image = market_models.Image.objects.create(
                user=request.user,
                title=request.data.get("title") or "internal",
                file=request.FILES["file"],
            )

        return response.Response(
            {
                "id": image.id,
                "url": image.url,
                "title": image.title,
            }
        )


class OrderImageViewSet(
    common_drf.dynamic_viewset(market_models.OrderImage),
):
    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["self"],
            )
        ]
    }

    def get_queryset(self):
        return market_models.OrderImage.objects.filter(
            order__user=self.request.user, image__user=self.request.user
        )


class NotifyViewSet(
    common_drf.dynamic_viewset(
        market_models.Notify,
        base_model_viewset=drf_viewsets.ReadOnlyModelViewSet,
    )
):
    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["self"],
            )
        ]
    }

    @decorators.action(methods=["post"], detail=True)
    def notify_id_set(self, request, *args, **kwargs):
        extra = request.user.extra
        if not extra:
            extra = {}

        extra["notify_id"] = kwargs["pk"]
        request.user.extra = extra
        request.user.save(update_fields=["extra"])

        return response.Response(status=200)

    def get_queryset(self):
        return market_models.Notify.objects.filter(
            user=self.request.user,
            user_id__gt=self.request.user.extra.get("notify_id", 0),
        )


class CoinTransactionViewSet(
    common_drf.dynamic_viewset(
        market_models.CoinTransaction,
        base_model_viewset=drf_viewsets.ReadOnlyModelViewSet,
    )
):
    filterset_class = market_filters.CoinTransactionFilter
    search_fields = [
        "id",
        "order_send__id",
        "user__username",
        "currency__code",
        "status",
        "amount",
        "txid",
        "address__address",
        "created_at",
    ]
    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["self"],
            )
        ]
    }
    _serializers_map = {
        "default": market_serializers.CoinTransactionSerializer,
        "csv_export": market_serializers.CoinTransactionSVSSerializer,
    }

    def get_queryset(self):
        return market_models.CoinTransaction.objects.filter(
            user=self.request.user
        )

    @extend_schema(
        responses=market_serializers.CoinTransactionSVSSerializer(many=True),
    )
    @decorators.action(
        methods=["get"],
        detail=False,
        pagination_class=None,
        renderer_classes=[common_renderers.CSVRenderer],
    )
    def csv_export(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)


class UserLimitsViewSet(
    common_mixins.ViewSetMixin,
    drf_viewsets.GenericViewSet,
):
    _permissions_map = {
        "default": [
            acl_permissions.RolePermissionChecker(
                roles=["client", "trader", "admin", "staff"],
            )
        ]
    }
    serializer_class = market_serializers.UserLimitsSerializer

    @extend_schema(
        responses=market_serializers.UserLimitsSerializer,
        operation_id="list_user_limits",
        summary="Get user limits",
        description="Returns trading limits, withdrawal limits and global system limits for the current user",  # noqa
    )
    def list(self, request, *args, **kwargs):
        serializer = self.get_serializer({})
        return response.Response(serializer.data)
