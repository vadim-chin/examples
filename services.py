import datetime
import functools
import logging

from constance import config as cfg
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from rest_framework import exceptions as drf_exceptions

from server.apps.acl import models as acl_models
from server.apps.common.services import notification_manager
from server.apps.market import choices as market_choices
from server.apps.market import models as market_models
from server.apps.market import states as market_states
from server.apps.market import utils as market_utils

logger = logging.getLogger(__name__)

notification_manager = notification_manager.NotificationManager()

TRADER_INVALID_TRANSITIONS = {
    market_choices.OrderStatusChoices.EXPIRED,
    market_choices.OrderStatusChoices.PAID,
    market_choices.OrderStatusChoices.CHECKING_RECIPE,
    market_choices.OrderStatusChoices.CHECKING,
    market_choices.OrderStatusChoices.CLIENT_RECALCULATED,
}

CLIENT_INVALID_TRANSITIONS = {
    market_choices.OrderStatusChoices.EXPIRED,
    market_choices.OrderStatusChoices.RECIPE_WAITING,
    market_choices.OrderStatusChoices.COMPLETED,
    market_choices.OrderStatusChoices.TRADER_RECALCULATED,
}


def check_state(is_trader, status_before, status_after):
    # client can set completed only after trader recalculation
    if (is_trader is False) and (
        status_after == market_choices.OrderStatusChoices.COMPLETED
        and status_before
        == market_choices.OrderStatusChoices.TRADER_RECALCULATED
    ):
        return

    if (is_trader and status_after in TRADER_INVALID_TRANSITIONS) or (
        is_trader is False and status_after in CLIENT_INVALID_TRANSITIONS
    ):
        if (
            is_trader is False
            and status_before
            == market_choices.OrderStatusChoices.TRADER_RECALCULATED
            and status_after == market_choices.OrderStatusChoices.COMPLETED
        ):
            return
        else:
            raise drf_exceptions.ValidationError(_("invalid status transition"))


# TODO: split logic to separate functions
def order_status_update(order, is_trader, status, user=None):
    state_validator = market_states.OrderStateValidator(
        is_fiat=order.src_currency.is_fiat,
        start_value=order.status,
        role=(
            market_states.Roles.TRADER
            if is_trader
            else market_states.Roles.CLIENT
        ),
    )
    try:
        is_valid, is_amount_freeze = state_validator.validate(status)  # noqa
    except drf_exceptions.ValidationError as e:
        message = f"Order #{order.id}, invalid status transition: status - {status}, user.is_trader - {is_trader}"  # noqa: E501
        try:
            notification_manager.send_notification(
                notification_type="handle_error",
                message=message,
                additional_data={},
            )
        except Exception as notify_exception:
            logger.exception(
                f"Failed to send notification: {str(notify_exception)}"
            )
        raise e

    # trader select client order. client sell usdt for rub or kzt
    # we nned to recalculate order
    if (
        status == market_choices.OrderStatusChoices.PROCESSING
        and order.src_currency.is_fiat is False
    ):
        if user is None:
            raise drf_exceptions.ValidationError(_("user is required"))

        order.status = status
        rm = RateManager(
            src_currency=order.src_currency,
            dst_currency=order.dst_currency,
            is_standard_bank=order.is_standard_bank,
        )

        wallet = market_models.Wallet.objects.get(
            user=user, currency=order.src_currency
        )
        order.dst_wallet = wallet
        order.dst_user = user
        current_date = str(datetime.date.today())

        # calculate the amount for client which he will need to send
        dst_amount = order.dst_amount
        order.src_amount = rm.client_coin_amount(dst_amount)
        order.amount_client = order.src_amount

        # calculate the amount for trader which he will receive
        # will be recalculated when trader confirms order
        order.amount_trader = rm.trader_coin_amount(dst_amount)
        order.amount_provider = rm.provider_coin_amount(dst_amount)
        # trader receives less than client send
        order.amount_provider_fee = order.src_amount - order.amount_trader

        # Use get_or_create to handle race conditions
        try:
            with transaction.atomic():
                ccl_objects = market_models.CardCurrentLimit.objects
                ccl_objects.select_for_update().get_or_create(
                    card=order.dst_card,
                    date=current_date,
                    defaults={
                        "amount_24h": order.dst_card.limit_amount_24h,
                        "qty_24h": order.dst_card.limit_qty_24h,
                    },
                )
        except Exception as e:
            logger.info(
                f"CardCurrentLimit already exists or creation failed: {str(e)}"
            )
            # CardCurrentLimit already exists, which is fine for this use case

        order.save(
            update_fields=[
                "status",
                "dst_wallet",
                "src_amount",
                "amount_trader",
                "amount_client",
                "amount_provider",
                "amount_provider_fee",
                "dst_user",
                "updated_at",
            ]
        )

    if status == market_choices.OrderStatusChoices.COMPLETED:
        # transfer money
        # check trader card limits
        current_date = str(datetime.date.today())

        # Handle CardCurrentLimit outside of main transaction to avoid race
        # condition issues
        ccl = None
        if (
            order.src_currency.is_fiat
            and order.dst_card
            and order.dst_card.is_limit_amount_24h
        ):
            # Handle CardCurrentLimit with proper race condition management
            # Try get_or_create first
            try:
                with transaction.atomic():
                    ccl_objects = market_models.CardCurrentLimit.objects
                    (ccl, created,) = ccl_objects.get_or_create(
                        card=order.dst_card,
                        date=current_date,
                        defaults={
                            "amount_24h": order.dst_card.limit_amount_24h,
                            "qty_24h": order.dst_card.limit_qty_24h,
                        },
                    )
            except Exception as e:
                msg = f"CardCurrentLimit get_or_create failed: {str(e)}"
                logger.info(msg)
                # If get_or_create failed due to race condition, get existing
                # First try current_date, then try any recent date
                try:
                    ccl_objects = market_models.CardCurrentLimit.objects
                    ccl = ccl_objects.get(
                        card=order.dst_card, date=current_date
                    )
                    logger.info(
                        f"Found existing CardCurrentLimit {ccl.id} for "
                        f"current date {current_date}"
                    )
                except market_models.CardCurrentLimit.DoesNotExist:
                    logger.warning(
                        f"CardCurrentLimit not found for current date "
                        f"{current_date} despite get_or_create failure"
                    )
                    # Try with date boundary tolerance
                    import datetime as dt_mod

                    yesterday = str(
                        (dt_mod.date.today() - dt_mod.timedelta(days=1))
                    )
                    tomorrow = str(
                        (dt_mod.date.today() + dt_mod.timedelta(days=1))
                    )
                    try:
                        ccl_objects = market_models.CardCurrentLimit.objects
                        ccl = ccl_objects.filter(
                            card=order.dst_card,
                            date__in=[yesterday, current_date, tomorrow],
                        ).first()
                        if ccl:
                            msg = f"Found CardCurrentLimit with date {ccl.date}"
                            msg += f" instead of {current_date}"
                            logger.info(msg)
                            # If wrong date, try to get correct date record
                            if str(ccl.date) != current_date:
                                msg = "Trying to get CardCurrentLimit for "
                                msg += f"date {current_date}"
                                logger.info(msg)
                                try:
                                    # Try to get record for current_date with
                                    # retry
                                    import time

                                    for retry in range(3):
                                        try:
                                            ccl_objects = (
                                                market_models.CardCurrentLimit.objects
                                            )
                                            correct_ccl = ccl_objects.get(
                                                card=order.dst_card,
                                                date=current_date,
                                            )
                                            ccl = correct_ccl
                                            msg = "Found CardCurrentLimit "
                                            msg += f"{ccl.id} for date "
                                            msg += f"{current_date} with "
                                            msg += "amount_24h="
                                            msg += f"{ccl.amount_24h}"
                                            logger.info(msg)
                                            break
                                        except (
                                            market_models.CardCurrentLimit.DoesNotExist
                                        ):
                                            if retry < 2:
                                                time.sleep(0.01)
                                                continue
                                            raise
                                except (
                                    market_models.CardCurrentLimit.DoesNotExist
                                ):
                                    # Record doesn't exist, create based on
                                    # wrong-date
                                    msg = "Creating CardCurrentLimit for date "
                                    msg += f"{current_date}"
                                    logger.info(msg)
                                    try:
                                        with transaction.atomic():
                                            ccl_objects = (
                                                market_models.CardCurrentLimit.objects
                                            )
                                            ccl = ccl_objects.create(
                                                card=order.dst_card,
                                                date=current_date,
                                                # Use values from wrong-date
                                                # record
                                                amount_24h=ccl.amount_24h,
                                                qty_24h=ccl.qty_24h,
                                            )
                                            msg = "Created CardCurrentLimit "
                                            msg += f"{ccl.id} for date "
                                            msg += f"{current_date} with "
                                            msg += "amount_24h="
                                            msg += f"{ccl.amount_24h}"
                                            logger.info(msg)
                                    except Exception as create_e:
                                        msg = "Failed to create "
                                        msg += f"CardCurrentLimit: {create_e}"
                                        logger.warning(msg)
                                        # Keep using wrong-date record as
                                        # fallback
                        else:
                            raise market_models.CardCurrentLimit.DoesNotExist()
                    except market_models.CardCurrentLimit.DoesNotExist:
                        # Very rare case: create it in another atomic block
                        msg = "CardCurrentLimit doesn't exist after "
                        msg += "IntegrityError, creating in new transaction"
                        logger.warning(msg)
                        try:
                            with transaction.atomic():
                                ccl_objects = (
                                    market_models.CardCurrentLimit.objects
                                )
                                ccl = ccl_objects.create(
                                    card=order.dst_card,
                                    date=current_date,
                                    amount_24h=order.dst_card.limit_amount_24h,
                                    qty_24h=order.dst_card.limit_qty_24h,
                                )
                        except Exception as final_e:
                            # Final fallback: another process created it
                            msg = f"Final creation attempt failed: {final_e}"
                            logger.warning(msg)
                            import time

                            # Small delay to allow other transactions to commit
                            time.sleep(0.01)
                            try:
                                ccl_objects = (
                                    market_models.CardCurrentLimit.objects
                                )
                                ccl = ccl_objects.get(
                                    card=order.dst_card, date=current_date
                                )
                            except (
                                market_models.CardCurrentLimit.DoesNotExist
                            ):
                                # Log more details about what's happening
                                card_id = order.dst_card.id
                                msg = "CardCurrentLimit still doesn't exist "
                                msg += f"for card {card_id} on date "
                                msg += f"{current_date}"
                                logger.error(msg)
                                # Check records for this card on any date
                                ccl_objects = (
                                    market_models.CardCurrentLimit.objects
                                )
                                existing_records = ccl_objects.filter(
                                    card=order.dst_card
                                ).values_list("date", flat=True)
                                msg = "Existing CardCurrentLimit records "
                                msg += f"for card {card_id}: "
                                msg += f"{list(existing_records)}"
                                logger.error(msg)
                                raise

        with transaction.atomic():
            # lock order for update
            writable_order = (
                market_models.Order.objects.exclude(
                    status=market_choices.OrderStatusChoices.COMPLETED
                )
                .select_for_update()
                .get(pk=order.pk)
            )

            # TODO: select two wallets by one query?
            if writable_order.src_currency.is_fiat:
                # limits only for client buy usdt
                if (
                    writable_order.dst_card
                    and writable_order.dst_card.is_limit_amount_24h
                ):
                    # Get or create CardCurrentLimit for current date in
                    # transaction
                    ccl_objects = market_models.CardCurrentLimit.objects
                    try:
                        (
                            ccl,
                            created,
                        ) = ccl_objects.select_for_update().get_or_create(
                            card=writable_order.dst_card,
                            date=current_date,
                            defaults={
                                "amount_24h": (
                                    writable_order.dst_card.limit_amount_24h
                                ),
                                "qty_24h": (
                                    writable_order.dst_card.limit_qty_24h
                                ),
                            },
                        )
                    except Exception as get_or_create_ex:
                        # Final fallback: try to get existing record without
                        # lock
                        logger.warning(
                            f"get_or_create failed in transaction: "
                            f"{get_or_create_ex}"
                        )
                        try:
                            ccl = ccl_objects.get(
                                card=writable_order.dst_card, date=current_date
                            )
                        except market_models.CardCurrentLimit.DoesNotExist:
                            # If record doesn't exist for current date, check
                            # with date boundary tolerance and use or create
                            import datetime as dt_mod

                            yesterday = str(
                                dt_mod.date.today() - dt_mod.timedelta(days=1)
                            )
                            tomorrow = str(
                                dt_mod.date.today() + dt_mod.timedelta(days=1)
                            )
                            ccl = ccl_objects.filter(
                                card=writable_order.dst_card,
                                date__in=[yesterday, current_date, tomorrow],
                            ).first()

                            if not ccl:
                                ccl = None

                    # TODO: only same fiat limit,
                    #  we cant track kzt to rub payments
                    if ccl and ccl.amount_24h < writable_order.src_amount:
                        writable_order.status = (
                            market_choices.OrderStatusChoices.CANCELED
                        )
                        writable_order.status_description = "limit exceeded"
                        writable_order.save(
                            update_fields=["status", "status_description"]
                        )

                        raise drf_exceptions.ValidationError(
                            _("limit exceeded")
                        )

                    if ccl:
                        ccl.amount_24h -= writable_order.src_amount
                        ccl.qty_24h -= 1

                        ccl.save(update_fields=["amount_24h", "qty_24h"])

                # client buy usdt for rub or kzt
                src_wallet = (
                    market_models.Wallet.objects.select_for_update().get(
                        id=writable_order.src_wallet_id
                    )
                )

                dst_wallet = (
                    market_models.Wallet.objects.select_for_update().get(
                        id=writable_order.dst_wallet_id,
                        balance__gte=order.dst_amount,
                    )
                )

                src_comment = (
                    _("client charging order #")
                    + str(order.pk)
                    + f" ({order.src_amount} {order.src_currency.code})"
                )
                dst_comment = (
                    _("client withdrawal order #")
                    + str(order.pk)
                    + f" ({order.src_amount} {order.src_currency.code})"
                )

                # the client's amount in coins purchased
                amount = order.dst_amount

                src_transaction_type = market_choices.TransactionTypeChoices.IN
                src_transaction_operation = (
                    market_choices.TransactionOperationChoices.BUY
                )

                dst_transaction_type = market_choices.TransactionTypeChoices.OUT
                dst_transaction_operation = (
                    market_choices.TransactionOperationChoices.SELL
                )

                src_wallet_prev_balance = src_wallet.balance
                dst_wallet_prev_balance = dst_wallet.balance

                src_wallet.balance += writable_order.dst_amount
                dst_wallet.balance -= writable_order.amount_trader

            else:
                # client sell usdt for rub or kzt
                src_wallet = (
                    market_models.Wallet.objects.select_for_update().get(
                        pk=writable_order.src_wallet_id,
                        balance__gte=writable_order.src_amount,
                    )
                )

                dst_wallet = (
                    market_models.Wallet.objects.select_for_update().get(
                        pk=writable_order.dst_wallet_id
                    )
                )

                src_comment = (
                    _("client withdrawal order #")
                    + str(order.pk)
                    + f" ({order.dst_amount} {order.dst_currency.code})"
                )
                dst_comment = (
                    _("client charging order #")
                    + str(order.pk)
                    + f" ({order.dst_amount} {order.dst_currency.code})"
                )

                amount = order.src_amount

                src_transaction_type = market_choices.TransactionTypeChoices.OUT
                src_transaction_operation = (
                    market_choices.TransactionOperationChoices.SELL
                )
                dst_transaction_type = market_choices.TransactionTypeChoices.IN
                dst_transaction_operation = (
                    market_choices.TransactionOperationChoices.BUY
                )

                # charge from client
                # src amount in coins with additional fee from provider and
                # maybe non standard bank
                src_wallet_prev_balance = src_wallet.balance
                dst_wallet_prev_balance = dst_wallet.balance

                src_wallet.balance -= order.amount_client
                dst_wallet.balance += order.amount_trader

            # save tx for the client
            client_tx = market_models.Transaction(
                user=writable_order.src_user,
                amount_before=src_wallet_prev_balance,
                amount=amount,
                wallet=src_wallet,
                order=writable_order,
                transaction_type=src_transaction_type,
                transaction_operation=src_transaction_operation,
                comment=src_comment,
            )

            trader_tx = market_models.Transaction(
                user=writable_order.dst_user,
                amount_before=dst_wallet_prev_balance,
                amount=order.amount_trader,
                wallet=dst_wallet,
                order=writable_order,
                transaction_type=dst_transaction_type,
                transaction_operation=dst_transaction_operation,
                comment=dst_comment,
            )

            client_tx.amount_after = src_wallet.balance
            trader_tx.amount_after = dst_wallet.balance

            client_tx.save()
            trader_tx.save()

            dst_wallet.save(update_fields=["balance"])
            src_wallet.save(update_fields=["balance"])

            status_before = writable_order.status
            writable_order.status = market_choices.OrderStatusChoices.COMPLETED
            status_after = writable_order.status

            writable_order.updated_at = datetime.datetime.now()
            writable_order.save(update_fields=["status", "updated_at"])

            market_models.OrderStatusLog.objects.create(
                order=writable_order,
                status_before=status_before,
                status_after=status_after,
            )
            order = writable_order

    else:
        with transaction.atomic():
            status_before = order.status
            update_fields = ["status", "updated_at"]

            if status == market_choices.OrderStatusChoices.CLIENT_RECALCULATED:
                if order.status_recalculated_attempts == 2:
                    raise drf_exceptions.ValidationError(
                        _("recalculated limit exceeded")
                    )

                update_fields.append("status_recalculated_attempts")
                order.status_recalculated_attempts += 1

            if status in (
                market_choices.OrderStatusChoices.CHECKING,
                market_choices.OrderStatusChoices.CHECKING_RECIPE,
            ):
                tm = timezone.now()
                tm_from = datetime.datetime.strptime(
                    cfg.CHECKING_BREAK_FROM, "%H:%M"
                )
                tm_to = tm_from + datetime.timedelta(
                    seconds=cfg.CHECKING_BREAK_DURATION_SECONDS
                )

                if tm_from < tm < tm_to:
                    # we in break time
                    expired_at = tm_to + datetime.timedelta(
                        seconds=cfg.ORDER_CHECKING_DURATION_SECONDS
                    )
                else:
                    expired_at = timezone.now() + datetime.timedelta(
                        seconds=cfg.ORDER_CHECKING_DURATION_SECONDS
                    )

                order.expired_at = expired_at
                update_fields.append("expired_at")

            order.status = status
            order.updated_at = datetime.datetime.now()
            order.save(update_fields=update_fields)
            status_after = status

            market_models.OrderStatusLog.objects.create(
                order=order,
                status_before=status_before,
                status_after=status_after,
            )

    order.refresh_from_db()

    # refresh all wallets
    if order.dst_wallet:
        order.dst_wallet.freezing_balance_refresh(order.src_currency.is_fiat)
    if order.src_wallet:
        order.src_wallet.freezing_balance_refresh(order.src_currency.is_fiat)

    message = f"Order #{order.id} status updated from {status_before} to {status_after}"  # noqa: E501
    notification_manager.send_notification(
        notification_type="channel_message", message=message, additional_data={}
    )

    return order


def order_status_update_by_staff(order, status, user, **kwargs):
    raise NotImplementedError


def wallet_amount_update_by_staff(staff, wallet, amount):
    if not acl_models.UserRole.objects.filter(
        user=staff, role__slug__in=["staff", "admin"]
    ).exists():
        raise drf_exceptions.PermissionDenied(_("permission denied"))

    wallet_id = wallet if isinstance(wallet, int) else wallet.pk

    with transaction.atomic():
        wallet = market_models.Wallet.objects.select_for_update().get(
            pk=wallet_id
        )

        amount_before = wallet.balance
        wallet.balance += amount
        if wallet.balance < 0:
            raise drf_exceptions.ValidationError(_("not enough money"))

        wallet.save(update_fields=["balance"])

        transaction_type = (
            market_choices.TransactionTypeChoices.IN
            if amount > 0
            else market_choices.TransactionTypeChoices.OUT
        )

        tx = market_models.Transaction.objects.create(
            user=wallet.user,
            operator=staff,
            amount_before=amount_before,
            amount_after=wallet.balance,
            amount=amount,
            wallet=wallet,
            transaction_type=transaction_type,
            transaction_operation=market_choices.TransactionOperationChoices.OPERATOR,  # noqa: E501
        )

        return tx


def decorator_rm_quantize(func):
    functools.wraps(func)

    def _decorator_quantize(self, *args, **kwargs):
        result = func(self, *args, **kwargs)
        return market_models.CurrencyRate.quantize(
            result,
            self.rate.dst_scale if self.is_client_buy else self.rate.src_scale,
        )

    return _decorator_quantize


class RateManager:
    def __init__(self, *args, **kwargs) -> None:
        if "rate" in kwargs:
            self.rate = kwargs["rate"]
            self.src_currency = self.rate.src_currency
            self.dst_currency = self.rate.dst_currency
        else:
            self.src_currency = kwargs["src_currency"]
            self.dst_currency = kwargs["dst_currency"]

            if isinstance(kwargs["src_currency"], str):
                self.src_currency = market_models.Currency.objects.get(
                    code=kwargs["src_currency"]
                )
            if isinstance(kwargs["dst_currency"], str):
                self.dst_currency = market_models.Currency.objects.get(
                    code=kwargs["dst_currency"]
                )

            self.rate = market_models.CurrencyRate.objects.get(
                src_currency=self.src_currency, dst_currency=self.dst_currency
            )

        self.is_standard_bank = kwargs.get("is_standard_bank", True)

        # client buy, trader(provider) sell
        # client and trader rates alaways higher than provider rate
        # client and trader rates are FIAT!
        if self.src_currency.is_fiat:
            # additional percentage for exchange rate
            # for example 100 rub = 1 usdt - base rate
            # client "buy" usdt from service for rub 100 + cfg.COIN_SELL / 100
            # trader "buy" usdt from service and sell it to client
            # for rub 100 + cfg.TRADER_COIN_SELL / 100

            self.client_fee = cfg.COIN_SELL / 100  # noqa # in percentage
            self.trader_fee = cfg.TRADER_COIN_SELL / 100  # noqa # in percentage

            # dst == coin
            self.scale = self.rate.dst_scale
            self.provider_rate = self.rate.dst_one_rate
            self.client_rate = self.rate.quantize(
                self.rate.dst_one_rate * (1 + self.client_fee), self.scale
            )
            self.trader_rate = self.rate.quantize(
                self.rate.dst_one_rate * (1 + self.trader_fee), self.scale
            )
        else:
            # client sell, trader(provider) buy
            # client "sell" usdt to service for rub 100 - cfg.COIN_BUY / 1000.00
            # trader "buy" usdt from service and sell it to client
            # for rub 100 - cfg.TRADER_COIN_BUY / 100

            self.client_fee = cfg.COIN_BUY / 100
            if not self.is_standard_bank:
                self.client_fee += cfg.NST_BANK_COIN_BUY / 100

            self.trader_fee = cfg.TRADER_COIN_BUY / 100

            # src == coin
            self.scale = self.rate.src_scale
            self.provider_rate = self.rate.src_one_rate
            self.client_rate = self.rate.quantize(
                self.rate.src_one_rate * (1 - self.client_fee), self.scale
            )
            self.trader_rate = self.rate.quantize(
                self.rate.src_one_rate * (1 - self.trader_fee), self.scale
            )

    # get client coins from amount of fiat
    def client_coin_amount(self, amount):
        """
        Calculate client amount in coins (dst currency) based on the amount
        in fiat (src currency).
        """
        return self.rate.quantize(amount / self.client_rate, self.scale)

    def provider_coin_amount(self, amount):
        """
        Calculate provider amount in coins (dst currency) based on the amount
        in fiat (src currency).
        """
        return self.rate.quantize(amount / self.provider_rate, self.scale)

    def trader_coin_amount(self, amount):
        """
        Calculate trader amount in coins (dst currency) based on the amount
        :param amount:
        :return:
        """
        return self.rate.quantize(amount / self.trader_rate, self.scale)


def orders_timeout_process(max_orders=100):
    """
    Process expired orders by setting their status to EXPIRED.

    Args:
        max_orders (int): Maximum number of orders to process in one batch

    Returns:
        int: Number of orders processed
    """
    dtm = timezone.now()
    processed_count = 0

    expired_orders = market_models.Order.objects.filter(
        expired_at__lt=dtm,
        src_currency__is_fiat=True,
        status__in=[
            market_choices.OrderStatusChoices.PROCESSING,
            market_choices.OrderStatusChoices.PAID,
        ],
    )[0:max_orders]

    for order in expired_orders:
        with transaction.atomic():
            try:
                order_to_update = (
                    market_models.Order.objects.select_for_update().get(
                        pk=order.pk,
                        src_currency__is_fiat=True,
                        status__in=[
                            market_choices.OrderStatusChoices.PROCESSING,
                            market_choices.OrderStatusChoices.PAID,
                        ],
                    )
                )
                order_to_update.status = (
                    market_choices.OrderStatusChoices.EXPIRED
                )
                order_to_update.save(update_fields=["status", "updated_at"])
                processed_count += 1

            except market_models.Order.DoesNotExist:
                logger.error(f"Order {order.pk} for timeout not found")

    return processed_count


def order_create(data, user):
    # data validated by serializer! we can trust it
    # src_currency exchange on dst_currency

    src_card_id = None
    trader_card_id = None
    order_status = market_choices.OrderStatusChoices.PENDING

    trader_wallet = None
    trader_user_id = None

    if data.get("src_bank") is None:
        is_standard_bank = True
    else:
        is_standard_bank = data.get("src_bank") and data["src_bank"].is_standard

    rm = RateManager(
        src_currency=data["src_currency"],
        dst_currency=data["dst_currency"],
        is_standard_bank=is_standard_bank,
    )

    # client exchange rub or kzt on usdt (buy usdt)
    if (
        data["src_currency"].code in ["rub", "kzt"]
        and data["dst_currency"].code == "usdt"
    ):
        src_amount = data["src_amount"]

        if src_amount <= 0:
            raise drf_exceptions.ValidationError(_("wrong amount"))

        # what client will be received in usdt
        dst_amount = rm.client_coin_amount(src_amount)

        # what trader must be withdrawn from wallet
        amount_client = dst_amount
        amount_trader = rm.trader_coin_amount(src_amount)
        amount_provider = rm.provider_coin_amount(src_amount)

        # clint received less than trader sent
        amount_provider_fee = amount_provider - dst_amount

        is_phone_active = False

        if data.get("src_is_sbp"):
            is_phone_active = True

        trader_card = market_utils.trader_card_find(
            data["src_currency"],
            src_amount,
            data["dst_currency"],
            amount_trader,
            bank_id=data.get("src_bank"),
            is_phone_active=is_phone_active,
        )

        if data.get("is_any_bank"):
            trader_card = market_utils.trader_card_find(
                data["src_currency"],
                src_amount,
                data["dst_currency"],
                amount_trader,
                is_phone_active=is_phone_active,
            )

        if trader_card is None:
            raise drf_exceptions.ValidationError(_("trader not found"))
        # we got wallet_id from
        # trader_card_find and after that we can get wallet
        trader_wallet = trader_card.wallet

        if not trader_wallet:
            raise drf_exceptions.ValidationError(_("trader wallet not found"))

        trader_card_id = trader_card.id
        trader_user_id = trader_card.user_id

        # create client wallet if not exists
        (
            client_wallet,
            is_created,
        ) = market_models.Wallet.get_or_create_by_currency(
            user=user, currency=data["dst_currency"]
        )

        order_status = market_choices.OrderStatusChoices.PROCESSING

        dst_currency = data["dst_currency"]

    elif data["src_currency"].code == "usdt" and data["dst_currency"].code in [
        "rub",
        "kzt",
    ]:
        # now only rub supported
        if data["dst_currency"].code != "rub":
            raise drf_exceptions.ValidationError(
                _("currency temporary not supported")
            )

        client_wallet = market_models.Wallet.objects.get(
            user=user, currency="usdt"
        )

        if not client_wallet:
            raise drf_exceptions.ValidationError(_("usdt wallet not found"))

        # find a bank by bank bin
        if "src_card_number" in data:
            data["src_bank"] = market_utils.get_bank_by_bin(
                data["src_card_number"]
            )

        dst_amount = data["dst_amount"]

        # calculate the amount for client which he will need to send
        src_amount = rm.client_coin_amount(dst_amount)
        amount_client = src_amount

        # calculate the amount for trader which he will receive
        # will be recalculated when trader confirms order
        amount_trader = rm.trader_coin_amount(dst_amount)
        amount_provider = rm.provider_coin_amount(dst_amount)
        # trader receives less than client send
        amount_provider_fee = src_amount - amount_trader

        if client_wallet.balance < src_amount:
            raise drf_exceptions.ValidationError(_("not enough money"))

        dst_currency = data["dst_currency"]

    else:
        raise drf_exceptions.ValidationError(_("currency not supported"))

    expired_at = timezone.now() + datetime.timedelta(
        seconds=settings.ORDER_VALID_DURATION_SECONDS
    )

    return {
        "src_user": user,
        "src_card_id": src_card_id,
        "src_wallet": client_wallet,
        "src_bank": data.get("src_bank"),
        "src_currency": data["src_currency"],
        "src_amount": src_amount,
        "dst_card_id": trader_card_id,
        "dst_wallet": trader_wallet,
        "dst_currency": dst_currency,
        "dst_amount": dst_amount,
        "dst_user_id": trader_user_id,
        "status": order_status,
        "amount_provider": amount_provider,
        "amount_client": amount_client,
        "amount_trader": amount_trader,
        "amount_provider_fee": amount_provider_fee,
        "expired_at": expired_at,
        "is_standard_bank": is_standard_bank,
    }
