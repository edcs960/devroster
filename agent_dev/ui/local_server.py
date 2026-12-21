"""HTTP server for the local screens (127.0.0.1 only).

`http.server.HTTPServer.server_bind` looks up the host's fully qualified name with
`socket.getfqdn`, a reverse DNS query that can stall for half a minute on some networks
(the desktop app took ~35 s to open). The local screens never use that name.

Every server here also puts its handler behind the browser session check in
``session``: a request without this process's session cookie gets no data.

Every server listens on a port of ``core.ui_ports`` only (T-182 D2): port 0 picks a free one of the
spare block, any other port outside the range is refused, so isolation can refuse the whole range.
"""

import socket
import socketserver
import sys
from http.server import ThreadingHTTPServer

from agent_dev.core import ui_ports
from agent_dev.domain.errors import DomainError, ErrorCode


class LocalHTTPServer(ThreadingHTTPServer):
    # Windows lets a second socket bind a port another one listens on when SO_REUSEADDR is set:
    # a busy screen port would then look free (T-182 D2). There the bind is exclusive instead.
    allow_reuse_address = sys.platform != "win32"
    # T-182 D17·D18·D22: GET paths this server answers without the session (screen_gate.admit).
    public_routes: frozenset[str] = frozenset()

    def __init__(self, server_address, RequestHandlerClass, bind_and_activate=True):
        from agent_dev.ui.screen_gate import guarded

        super().__init__(server_address, guarded(RequestHandlerClass), bind_and_activate)

    def server_bind(self):
        self._exclusive()
        host, port = self.server_address[:2]
        if port == 0:
            ui_ports.pick(lambda chosen: self._bind_to(host, chosen))
        elif ui_ports.allowed(port):
            socketserver.TCPServer.server_bind(self)
        else:
            raise DomainError(ErrorCode.INVALID_INPUT, ui_ports.OUT_OF_RANGE)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = port

    def _exclusive(self):
        if sys.platform == "win32":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)

    def _bind_to(self, host, port):
        """A candidate is taken only once it listens: with SO_REUSEADDR two sockets may bind the
        same port on Linux and the first to listen keeps it. A failed one is closed for a new one."""
        self.server_address = (host, port)
        try:
            socketserver.TCPServer.server_bind(self)
            self.socket.listen(self.request_queue_size)
        except OSError:
            self.socket.close()
            self.socket = socket.socket(self.address_family, self.socket_type)
            self._exclusive()
            raise
