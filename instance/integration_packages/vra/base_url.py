import ipaddress
from urllib.parse import urlsplit

from instance.core.runtime_mode import check_mock_request, is_mock_mode, locked_mock_url


def vra_base_url(server: str) -> str:
    mock_schedulers = is_mock_mode()
    target = locked_mock_url()
    server = server.strip()
    if not server:
        raise ValueError("A vRA server URL or hostname is required")

    has_scheme = server.startswith(("http://", "https://"))
    if has_scheme:
        base = server
    else:
        host = urlsplit(f"//{server}").hostname
        is_local = host == "localhost"
        if host is not None:
            try:
                is_local = is_local or ipaddress.ip_address(host).is_loopback
            except ValueError:
                pass
        scheme = "http" if mock_schedulers and (is_local or target is not None) else "https"
        base = f"{scheme}://{server}"
    base = base.rstrip("/")
    if target is not None:
        check_mock_request(base)
        parsed = urlsplit(base)
        if parsed.path or parsed.query or parsed.fragment:
            raise ValueError("The locked mock server must not contain a path, query or fragment")
    elif mock_schedulers:
        parsed = urlsplit(base)
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"127.0.0.1", "::1", "localhost"}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("The JSONB mock scheduler only accepts a local HTTP vRA server")
    return base
