"""https_server.py – HTTPS listener next to the plain HTTP one, same Flask app."""
from __future__ import annotations

import logging
import ssl

from werkzeug.serving import ThreadedWSGIServer

from tls_mgr import TlsManager

log = logging.getLogger(__name__)
HANDSHAKE_TIMEOUT_S = 10


class HttpsServer(ThreadedWSGIServer):
    """Handshakes in the worker thread, so a silent client cannot block the port,
    and reads the context per connection, so a new certificate needs no restart."""

    def __init__(self, host: str, port: int, app, tls: TlsManager) -> None:
        super().__init__(host, port, app)
        self._tls = tls
        self.ssl_context = tls.context   # tells the request handler that the scheme is https

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(HANDSHAKE_TIMEOUT_S)
            request = self._tls.context.wrap_socket(request, server_side=True)
            request.settimeout(None)
        except (ssl.SSLError, OSError) as exc:
            log.debug("TLS handshake with %s failed: %s", client_address[0], exc)
            self.shutdown_request(request)
            return
        super().process_request_thread(request, client_address)
