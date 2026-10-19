"""Offline enforcement, in two layers.

Layer 1 (here): an in-process guard on outbound connections. Cheap, portable, and
enough to catch an accidental HTTP client smuggled into a code path. It is NOT a
security boundary -- code that resolves the symbol at import time before the
guard is installed, or that uses a pre-opened fd, can bypass it.

Layer 2 (runbook): the offline test suite is executed inside
`bwrap --unshare-net`, which gives the process no network interface at all.
That is the layer the claim "offline" actually rests on; this module is the
belt, bwrap is the braces.

Two modes:

  strict (default)  no endpoint may be reached except those allowed explicitly.
                    Used by the kernel when it runs without a model.
  serve             the local UI: may bind and accept on loopback, and may reach
                    loopback. Everything off-machine is still refused.
"""
from __future__ import annotations

import socket

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}
_installed = False
_ENDPOINTS: set[tuple[str, int]] = set()
_SERVE = False


class NetworkBlocked(RuntimeError):
    pass


def install(allow: set[tuple[str, int]] | None = None, serve: bool = False) -> None:
    """allow=… permits exactly those endpoints; serve=True additionally permits
    loopback (bind and connect) for the local UI."""
    global _installed, _SERVE
    _ENDPOINTS.clear()
    _ENDPOINTS.update(allow or set())
    _SERVE = bool(serve)
    if _installed:
        return

    real_socket = socket.socket
    real_create = socket.create_connection
    real_getaddr = socket.getaddrinfo

    def _host(address) -> str:
        return str(address[0]) if isinstance(address, tuple) and address else str(address)

    def _permitted(address) -> bool:
        if not isinstance(address, tuple) or len(address) < 2:
            return False
        host = str(address[0])
        if (host, int(address[1])) in _ENDPOINTS:
            return True
        # The local page talks to its own server on 127.0.0.1. That is loopback,
        # not network access, so it stays allowed in serve mode.
        return _SERVE and host in _LOOPBACK

    class GuardedSocket(real_socket):                 # type: ignore[misc,valid-type]
        def connect(self, address):
            if not _permitted(address):
                raise NetworkBlocked(f"refused connection to {_host(address)!r}")
            return super().connect(address)

        def connect_ex(self, address):
            if not _permitted(address):
                raise NetworkBlocked(f"refused connection to {_host(address)!r}")
            return super().connect_ex(address)

        def bind(self, address):
            if not (_SERVE and _host(address) in _LOOPBACK):
                raise NetworkBlocked(f"refused to bind {_host(address)!r}")
            return super().bind(address)

    def guarded_create_connection(address, *a, **kw):
        if not _permitted(address):
            raise NetworkBlocked(f"refused connection to {_host(address)!r}")
        return real_create(address, *a, **kw)

    def guarded_getaddrinfo(host, *a, **kw):
        if host not in _LOOPBACK and not any(h == host for h, _ in _ENDPOINTS):
            raise NetworkBlocked(f"refused DNS for {host!r}")
        return real_getaddr(host, *a, **kw)

    socket.socket = GuardedSocket                     # type: ignore[assignment]
    socket.create_connection = guarded_create_connection  # type: ignore[assignment]
    socket.getaddrinfo = guarded_getaddrinfo          # type: ignore[assignment]
    _installed = True


def installed() -> bool:
    return _installed
