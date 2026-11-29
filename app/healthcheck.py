"""`python -m app.healthcheck`: exit 0 if the server answers on HOST/PORT. Used by the Docker image."""
import urllib.request

from . import config


def url() -> str:
    # a wildcard address means "listen everywhere"; connect over loopback instead
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(config.HOST, config.HOST)
    if ":" in host:
        host = f"[{host}]"
    return f"http://{host}:{config.PORT}/login"


if __name__ == "__main__":
    # no proxy: HTTP_PROXY must not redirect a check of this container
    urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url(), timeout=4)
