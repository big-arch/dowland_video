"""Сетевая политика отдельного процесса загрузки. Не применяется к Telegram."""
from __future__ import annotations

import ipaddress
import socket
import sys
from urllib.parse import urlsplit

from .links import public_address, public_host

_FAKE_IP = ipaddress.ip_network("198.18.0.0/15")


class AddressGuard:
    """Проверяем тот же результат DNS, который будет передан connect()."""

    def __init__(self, allow_fake_ip: bool, proxy: str | None = None):
        self._resolver = socket.getaddrinfo
        self._allow_fake_ip = allow_fake_ip
        self._vpn_ips: set[str] = set()
        self._proxy: set[tuple[str, int]] = set()
        if proxy:
            parsed = urlsplit(proxy)
            if parsed.hostname and parsed.port:
                self._proxy = {(a[4][0], a[4][1]) for a in self._resolver(parsed.hostname, parsed.port)}

    def resolve(self, host, port, *args, **kwargs):
        name = host.decode("ascii") if isinstance(host, bytes) else host
        if not isinstance(name, str) or (not public_host(name) and (name, port) not in self._proxy):
            raise OSError("Blocked local address")
        addresses = self._resolver(host, port, *args, **kwargs)
        for *_, addr in addresses:
            ip = addr[0]
            if public_address(ip) or addr[:2] in self._proxy:
                continue
            # Некоторые VPN назначают имена из 198.18/15. Разрешение действует
            # лишь для результата DNS публичного имени, не для IP в ссылке.
            if self._allow_fake_ip and ipaddress.ip_address(ip) in _FAKE_IP:
                self._vpn_ips.add(ip)
                continue
            raise OSError("Blocked private DNS result")
        return addresses

    def audit(self, event: str, args: tuple) -> None:
        if event != "socket.connect":
            return
        address = args[1]
        if isinstance(address, tuple) and (
            public_address(address[0]) or address[0] in self._vpn_ips or address[:2] in self._proxy
        ):
            return
        raise OSError("Blocked local connection")

    def install(self) -> None:
        # Только для одноразового процесса. Срабатывает и для редиректов,
        # отдельных дорожек, манифестов и фрагментов.
        socket.getaddrinfo = self.resolve
        sys.addaudithook(self.audit)
