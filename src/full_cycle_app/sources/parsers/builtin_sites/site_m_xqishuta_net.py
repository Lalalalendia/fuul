from __future__ import annotations

# The mobile host is a distinct built-in domain so the registry keeps its
# one-domain/one-module invariant. All executable behavior is delegated to the
# authoritative xqishuta implementation to prevent the two hosts from drifting.
from . import site_xqishuta_net as _base


def build_profile(profile_cls):
    profile = _base.build_profile(profile_cls)
    profile.name = "m.xqishuta.net"
    profile.domains = ["m.xqishuta.net"]
    return profile


def __getattr__(name: str):
    return getattr(_base, name)
