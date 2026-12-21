"""The one HTTP response writer of the local screens: JSON or file bytes with the security headers."""

import json

from agent_dev.ui.shared_assets import with_integrity

# Every screen and page answer (T-182 D19: images arrive as blob: object URLs fetched by the screen).
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; "
    "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)


def send(handler, data, kind="application/json", status=200, filename=None):
    if kind == "application/json":
        data = json.dumps(data, ensure_ascii=False).encode("utf-8")
    elif kind == "text/html":
        data = with_integrity(data)
    handler.send_response(status)
    handler.send_header(
        "Content-Type",
        kind + ("; charset=utf-8" if kind != "application/zip" and not kind.startswith("image/") else ""),
    )
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.send_header("Content-Security-Policy", CSP)
    handler.send_header("Cross-Origin-Opener-Policy", "same-origin")  # T-182 D20 ②
    if filename:
        handler.send_header("Content-Disposition", 'attachment; filename="' + filename + '"')
    handler.end_headers()
    handler.wfile.write(data)
