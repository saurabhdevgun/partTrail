"""Working out which company a request is for from its host name.

acme-trucks.parttrail.app -> "acme-trucks". The bare domain (parttrail.app) and www are the
public site and have no tenant. Any other host is refused, which also stops Host-header tricks.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

SLUG_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{1,61}[a-z0-9])$")
PUBLIC_LABELS = frozenset({"www"})


class UnknownHostError(ValueError):
    """The host is not this service's domain or one of its company subdomains."""


@dataclass(frozen=True)
class HostInfo:
    slug: str | None  # None for the public site


def parse_host(host: str, base_domain: str) -> HostInfo:
    hostname = host.strip().lower().rstrip(".")
    if hostname.startswith("["):  # IPv6 literal: never one of ours
        raise UnknownHostError(host)
    hostname = hostname.split(":", 1)[0]
    if hostname == base_domain:
        return HostInfo(slug=None)
    suffix = "." + base_domain
    if not hostname.endswith(suffix):
        raise UnknownHostError(host)
    label = hostname[: -len(suffix)]
    if label in PUBLIC_LABELS:
        return HostInfo(slug=None)
    if "." in label or not SLUG_RE.match(label):
        raise UnknownHostError(host)
    return HostInfo(slug=label)
