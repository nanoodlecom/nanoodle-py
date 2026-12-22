"""Keep-alive HTTP connections for the default transport.

A TLS handshake costs far more than the request it carries, and a run polls the
same host every few seconds. Connections are therefore kept and reused, under
one rule that comes before speed: **a POST is never sent twice.** It may have
been billed as soon as its bytes left, so when a reused connection turns out to
be dead only a GET is tried again.
"""

import http.client
import os
import select
import ssl
import threading
import time
import urllib.parse
import urllib.request

# How long an unused connection stays usable. Servers close idle ones after a
# while, and a POST that crosses such a close is lost without a retry, so POSTs
# take only connections used moments ago.
IDLE_GET_S = 30.0
IDLE_POST_S = 4.0
MAX_IDLE_PER_HOST = 32
# Reaching a server is quick or it is not going to happen; the answer may take long.
CONNECT_TIMEOUT_S = 30.0

_PORTS = {"http": 80, "https": 443}


def origin_of(url):
    """(scheme, host, port) of an http(s) URL; None for anything else."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in _PORTS or not parts.hostname:
        return None
    return scheme, parts.hostname, _PORTS[scheme] if port is None else port


def uses_proxy(url):
    """Whether the environment routes this URL through a proxy."""
    scheme, host, port = origin_of(url)
    return scheme in urllib.request.getproxies() and not urllib.request.proxy_bypass("%s:%d" % (host, port))


_context = None
_context_lock = threading.Lock()


def tls_context():
    """One TLS context for the process: building one reads the whole CA store."""
    global _context
    with _context_lock:
        if _context is None:
            # The hook of PEP 476, so a program that replaced it keeps its choice.
            _context = ssl._create_default_https_context()
        return _context


def _still_open(conn):
    """An idle connection must be silent: readable means closed, or out of step."""
    if conn.sock is None or getattr(conn.sock, "pending", int)():
        return False
    try:
        if hasattr(select, "poll"):     # select() cannot watch descriptors past 1023
            poller = select.poll()
            poller.register(conn.sock, select.POLLIN)
            return not poller.poll(0)
        return not select.select([conn.sock], [], [], 0)[0]
    except (OSError, ValueError):
        return False


class Pool(object):
    def __init__(self):
        self._idle = {}     # origin -> [(connection, time it became idle)], newest last
        self._lock = threading.Lock()

    def take(self, origin, max_idle):
        """A connection that is still open, or None."""
        oldest_ok = time.monotonic() - max_idle
        while True:
            with self._lock:
                idle = self._idle.get(origin)
                if not idle:
                    return None
                # The newest may do when the older ones no longer would.
                conn, since = idle[-1]
                if since < oldest_ok:
                    return None
                idle.pop()
            if _still_open(conn):
                return conn
            conn.close()

    def put(self, origin, conn):
        now = time.monotonic()
        with self._lock:
            idle = self._idle.setdefault(origin, [])
            idle.append((conn, now))
            expired = [c for c, since in idle if since < now - IDLE_GET_S]
            idle[:] = idle[len(expired):]
            if len(idle) > MAX_IDLE_PER_HOST:
                expired.append(idle.pop(0)[0])
        for conn in expired:
            conn.close()

    def forget(self):
        """Drop every connection unclosed: after a fork they belong to the parent."""
        self._lock = threading.Lock()
        self._idle = {}


POOL = Pool()
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=POOL.forget)


def connect(origin, timeout):
    """A new connection. Raises OSError when the server cannot be reached."""
    scheme, host, port = origin
    limit = CONNECT_TIMEOUT_S if timeout is None else min(CONNECT_TIMEOUT_S, timeout)
    if scheme == "https":
        conn = http.client.HTTPSConnection(host, port, timeout=limit, context=tls_context())
    else:
        conn = http.client.HTTPConnection(host, port, timeout=limit)
    try:
        conn.connect()
    except BaseException:
        conn.close()
        raise
    return conn
