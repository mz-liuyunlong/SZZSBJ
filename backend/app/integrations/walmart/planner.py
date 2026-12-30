"""Walmart identity syntax. Authority always comes from the reviewed store scope."""

import re


class WalmartPlanError(ValueError):
    pass


def valid_store(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"(?:CN|HK)[0-9]{4}", value) is not None
