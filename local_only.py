"""Local only: the app answers on this machine, to its own pages.

MedCode AI calls paid models with its owner's API key and keeps that key and
other settings on this machine. So, unless its owner says otherwise:

- It listens on 127.0.0.1 only (MEDCODE_HOST names another address, for
  example 0.0.0.0 for every network interface; then anyone who can reach
  this machine can use the app and its key). The port is 5000 unless
  MEDCODE_PORT names another.
- It answers only requests addressed to this machine by name: the Host of a
  request must be localhost, 127.0.0.1 or ::1, or a name listed in
  MEDCODE_ALLOWED_HOSTS (comma-separated). This stops a web page elsewhere
  from reaching the app through a name of its own that points here (DNS
  rebinding). Anything else is answered with 403 and does nothing.

No network, no model call, nothing but the standard library and Flask.
"""

import os

from flask import request

HOST_ENV = "MEDCODE_HOST"
PORT_ENV = "MEDCODE_PORT"
ALLOWED_ENV = "MEDCODE_ALLOWED_HOSTS"
HOST_DEFAULT = "127.0.0.1"
PORT_DEFAULT = 5000
LOCAL_NAMES = ("localhost", "127.0.0.1", "::1")


def host():
    """The address the app listens on."""
    return os.environ.get(HOST_ENV, "").strip() or HOST_DEFAULT


def port():
    """The port the app listens on: MEDCODE_PORT when it is a port number, else 5000."""
    raw = os.environ.get(PORT_ENV, "").strip()
    return int(raw) if raw.isdigit() and 0 < int(raw) < 65536 else PORT_DEFAULT


def allowed_names():
    """The host names a request may be addressed to, lower case."""
    extra = [n.strip().lower() for n in os.environ.get(ALLOWED_ENV, "").split(",") if n.strip()]
    return set(LOCAL_NAMES) | set(extra)


def name_of(host_header):
    """The host name of a Host header, without its port, lower case."""
    h = (host_header or "").strip().lower()
    if h.startswith("["):                      # [::1]:5000
        return h[1:h.find("]")] if "]" in h else ""
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


def init(app):
    """Refuse, in every route of the app, a request addressed to another name."""
    @app.before_request
    def _local_only():
        if name_of(request.host) not in allowed_names():
            return ("This app answers only on this machine (localhost). To reach it by another "
                    "name, list that name in %s." % ALLOWED_ENV, 403,
                    {"Content-Type": "text/plain; charset=utf-8"})
        return None
