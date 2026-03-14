import logging

# import fastjsonschema

# from django.db.models import Q

logger = logging.getLogger(__name__)

schemas = {
    "tinkoff": {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "group": {"type": "string", "enum": ["INCOME"]},
            "amount": {
                "type": "object",
                "properties": {
                    "currency": {
                        "type": "object",
                        "properties": {
                            "code": {"type": "integer"},
                            "name": {"type": "string"},
                            "strCode": {"type": "string"},
                        },
                        "required": ["code", "name", "strCode"],
                    },
                    "value": {"type": "number"},
                },
                "required": ["currency", "value"],
            },
            "senderDetails": {"type": "string"},
        },
        "required": ["id", "group", "amount", "senderDetails"],
    },
    "sber": {
        "type": "object",
        "properties": {
            "correspondent": {"type": "string"},
            "operationAmount": {
                "type": "object",
                "properties": {
                    "amount": {
                        "type": "number",
                        "minimum": 0,
                        "exclusiveMinimum": True,
                    },
                    "currencyCode": {"type": "string", "enum": ["RUR"]},
                },
                "required": ["amount", "currencyCode"],
            },
            "fromResource": {
                "type": "object",
                "properties": {"displayedValue": {"type": "string"}},
                "required": ["displayedValue"],
            },
            "uohId": {"type": "string"},
            "ufsId": {"type": "string"},
            "date": {"type": "string", "format": "date-time"},
            "description": {"type": "string"},
        },
        "required": [
            "correspondent",
            "operationAmount",
            "fromResource",
            "uohId",
            "ufsId",
            "date",
            "description",
        ],
    },
}


class TinkoffResolver:
    def resolve(self, bank_ops: list):
        # orders = []
        # from server.apps.market import models as market_models

        # query = Q()

        for bank_op in bank_ops:

            print(bank_op)


class SberResolver:
    def resolve(self, bank_ops: list):
        # orders = []
        for bank_op in bank_ops:
            print(bank_op)
