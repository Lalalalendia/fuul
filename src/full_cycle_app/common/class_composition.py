from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T", bound=type)


def composed_from(*providers: type) -> Callable[[T], T]:
    """Attach provider methods to a concrete class without adding providers to its MRO.

    Providers are intentionally plain method containers.  Dunder attributes are not
    copied; lifecycle methods that rely on ``super()`` belong on the concrete shell
    base instead.  The helper keeps the runtime call surface unchanged while making
    ownership of the Qt base class explicit.
    """

    def decorate(cls: T) -> T:
        for provider in providers:
            for name, value in provider.__dict__.items():
                if name.startswith("__") and name.endswith("__"):
                    continue
                if name in cls.__dict__:
                    raise TypeError(f"{cls.__name__} already defines composed attribute {name!r}")
                setattr(cls, name, value)
        cls.__composed_providers__ = providers
        return cls

    return decorate
