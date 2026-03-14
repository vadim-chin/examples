from enum import Enum

from rest_framework import exceptions as drf_exceptions

from server.apps.market.choices import OrderStatusChoices as OSC


# we have sell, buy and roles: client, trader
class Roles(Enum):
    CLIENT = "client"
    TRADER = "trader"
    AUTO = "auto"


class OrderStateMachine:
    _current_state = None
    _current_role = None

    @property
    def states(self):
        raise NotImplementedError

    @property
    def amount_freeze_states(self):
        raise NotImplementedError

    def __init__(self, start_value=None, role: Roles = Roles.CLIENT):
        if start_value and isinstance(start_value, (list, tuple)):
            start_value = start_value[0]

        self._current_state = start_value or self.paths[0][0]
        self._current_role = role

        if self._current_state not in self.states:
            raise drf_exceptions.ValidationError(
                f"invalid state {self._current_state}"
            )

    def validate(self, new_state, raise_exception=True):
        if isinstance(new_state, (list, tuple)):
            new_state = new_state[0]

        available_states = self.states.get(self._current_state)

        if new_state not in available_states.get(self._current_role, {}):
            if raise_exception:
                raise drf_exceptions.ValidationError(
                    f"invalid transition from {self._current_state} to {new_state}"  # noqa E501
                )
            return False

        return True


class ClientOrderBuyCoinsStateMachine(OrderStateMachine):
    amount_freeze_states = {
        OSC.PROCESSING,
        OSC.PAID,
        OSC.RECIPE_WAITING,
        OSC.CLIENT_RECALCULATED,
        OSC.CHECKING,
        OSC.CHECKING_RECIPE,
        OSC.TRADER_RECALCULATED,
    }

    states = {
        OSC.PROCESSING: {
            Roles.AUTO: {
                OSC.EXPIRED,
                OSC.COMPLETED,
            },
            Roles.CLIENT: {
                OSC.PAID,
                OSC.CHECKING,
                OSC.CHECKING_RECIPE,
                OSC.CLIENT_RECALCULATED,
                OSC.CANCELED,
            },
            Roles.TRADER: {OSC.TRADER_RECALCULATED, OSC.COMPLETED},
        },
        OSC.PAID: {
            Roles.AUTO: {
                OSC.EXPIRED,
                OSC.COMPLETED,
            },
            Roles.CLIENT: {
                OSC.CHECKING,
                OSC.CHECKING_RECIPE,
                OSC.CLIENT_RECALCULATED,
                OSC.CANCELED,
            },
            Roles.TRADER: {OSC.TRADER_RECALCULATED, OSC.COMPLETED},
        },
        OSC.EXPIRED: {
            Roles.CLIENT: {
                OSC.CHECKING,
                OSC.CHECKING_RECIPE,
                OSC.CLIENT_RECALCULATED,
            },
            Roles.TRADER: {
                OSC.COMPLETED,
                OSC.TRADER_RECALCULATED,
                OSC.RECIPE_WAITING,
            },
        },
        OSC.RECIPE_WAITING: {
            Roles.CLIENT: {
                OSC.CHECKING_RECIPE,
                OSC.CANCELED,
            },
            Roles.TRADER: {
                OSC.COMPLETED,
            },
        },
        OSC.CLIENT_RECALCULATED: {
            Roles.AUTO: {
                OSC.COMPLETED,
            },
            Roles.CLIENT: {
                OSC.CANCELED,
            },
            Roles.TRADER: {
                OSC.CANCELED,
                OSC.RECIPE_WAITING,
                OSC.COMPLETED,
            },
        },
        OSC.CANCELED: {
            Roles.CLIENT: {
                OSC.CHECKING,
                OSC.CHECKING_RECIPE,
                OSC.CLIENT_RECALCULATED,
            },
            Roles.TRADER: {
                OSC.TRADER_RECALCULATED,
                OSC.COMPLETED,
            },
        },
        OSC.CHECKING: {
            Roles.AUTO: {
                OSC.COMPLETED,
            },
            Roles.CLIENT: {
                OSC.CLIENT_RECALCULATED,
                OSC.CANCELED,
                OSC.CHECKING_RECIPE,
            },
            Roles.TRADER: {
                OSC.RECIPE_WAITING,
                OSC.TRADER_RECALCULATED,
                OSC.COMPLETED,
                OSC.CANCELED,
            },
        },
        OSC.CHECKING_RECIPE: {
            Roles.AUTO: {
                OSC.COMPLETED,
            },
            Roles.CLIENT: {
                OSC.CLIENT_RECALCULATED,
                OSC.CANCELED,
            },
            Roles.TRADER: {
                OSC.TRADER_RECALCULATED,
                OSC.CANCELED,
                OSC.COMPLETED,
            },
        },
        OSC.TRADER_RECALCULATED: {
            Roles.CLIENT: {
                OSC.CANCELED,
                OSC.COMPLETED,
            },
        },
    }


class ClientOrderSellCoinsStateMachine(OrderStateMachine):
    amount_freeze_states = {}

    states = {
        OSC.PENDING: {
            Roles.CLIENT: {
                OSC.CANCELED,
            },
            Roles.TRADER: {
                OSC.PROCESSING,
            },
        },
        OSC.PROCESSING: {
            Roles.AUTO: {
                OSC.PENDING,
            },
            Roles.CLIENT: {
                OSC.CANCELED,
            },
            Roles.TRADER: {
                OSC.COMPLETED,
                OSC.PENDING,
            },
        },
        OSC.COMPLETED: {},
        OSC.CANCELED: {},
    }


class OrderStateValidator:
    _state_machines = {
        "BUY_COINS": ClientOrderBuyCoinsStateMachine,
        "SELL_COINS": ClientOrderSellCoinsStateMachine,
    }
    _sm = None

    def __init__(
        self, is_fiat: bool, start_value: OSC = None, role: Roles = Roles.CLIENT
    ) -> None:
        cls = self._state_machines["BUY_COINS" if is_fiat else "SELL_COINS"]
        self._sm = cls(start_value, role)

    def validate(self, new_state, raise_exception=True):
        res = self._sm.validate(new_state, raise_exception)
        if not res:
            return False, False

        return res, new_state in self._sm.amount_freeze_states
