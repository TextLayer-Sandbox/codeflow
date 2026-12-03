"""Decorator that marks a pytest test function as a golden scenario."""

from collections.abc import Callable
from typing import TypeVar

SCENARIO_ATTRIBUTE = "__codeflows_scenario__"

TestFunction = TypeVar("TestFunction", bound=Callable[..., object])


def golden_scenario(name: str) -> Callable[[TestFunction], TestFunction]:
    """Mark a test function as the golden scenario called `name`.

    Only sets an attribute on the function and returns it unchanged, so the
    test runs normally under plain pytest.
    """

    def decorate(function: TestFunction) -> TestFunction:
        setattr(function, SCENARIO_ATTRIBUTE, name)
        return function

    return decorate
