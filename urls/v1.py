from rest_framework import routers

from server.apps.market.api import v1 as market_api

app_name = "v1_market"

router = routers.DefaultRouter(trailing_slash=True)

router.register(
    "market/order", market_api.OrderViewSet, basename="OrderViewSet"
)

router.register(
    "market/wallet", market_api.WalletViewSet, basename="WalletViewSet"
)

router.register("market/bank", market_api.BankViewSet, basename="BankViewSet")

router.register(
    "market/currency", market_api.CurrencyViewSet, basename="CurrencyViewSet"
)

router.register(
    "market/currency-rate",
    market_api.CurrencyRateViewSet,
    basename="CurrencyRateViewSet",
)

router.register(
    "market/order-send",
    market_api.OrderSendViewSet,
    basename="OrderSendViewSet",
)


router.register(
    "market/tag",
    market_api.TagViewSet,
    basename="TagViewSet",
)

router.register(
    "market/transactions",
    market_api.TransactionViewSet,
    basename="TransactionViewSet",
)

router.register(
    "market/image", market_api.ImageViewSet, basename="ImageViewSet"
)


router.register(
    "market/order-image",
    market_api.OrderImageViewSet,
    basename="OrderImageViewSet",
)

router.register(
    "market/notify",
    market_api.NotifyViewSet,
    basename="NotifyViewSet",
)

router.register(
    "market/coin-transaction",
    market_api.CoinTransactionViewSet,
    basename="CoinTransactionViewSet",
)

router.register("market/card", market_api.CardViewSet, basename="CardViewSet")
router.register(
    "market/mobile-card",
    market_api.MobileCardViewSet,
    basename="MobileCardViewSet",
)

router.register(
    "market/user-limits",
    market_api.UserLimitsViewSet,
    basename="UserLimitsViewSet",
)

urlpatterns = router.urls
