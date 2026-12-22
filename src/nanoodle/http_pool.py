"""Keep-alive HTTP connections for the default transport.

A TLS handshake costs far more than the request it carries, and a run polls the
same host every few seconds. Connections are therefore kept and reused, under
one rule that comes before speed: **a POST is never sent twice.** It may have
been billed as soon as its bytes left, so when a reused connection turns out to
be dead only a GET is tried again.
"""

import functools
import http.client
import io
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
MAX_IDLE = 128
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


def _time_left(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("timed out")
    return left


class _Reads(io.RawIOBase):
    """What arrives on a connection. Each wait gets only the time its exchange has left: the
    timeout of a socket starts again with every byte, so a slow drip would never end."""

    def __init__(self, sock, exchange):
        self._sock = sock       # the connection forgets it before the last read
        self._raw = sock.makefile("rb", buffering=0)
        self._exchange = exchange

    def readable(self):
        return True

    def readinto(self, buffer):
        self._exchange.limit_wait(self._sock)
        return self._raw.readinto(buffer)

    def close(self):
        self._raw.close()
        super().close()


class _Answer(http.client.HTTPResponse):
    """The final answer. http.client takes "103 Early Hints" for one and leaves the real answer
    on the connection, where the next request would read it as its own."""

    def __init__(self, sock, *args, exchange, **kwargs):
        super().__init__(sock, *args, **kwargs)
        self.fp.close()
        self.fp = io.BufferedReader(_Reads(sock, exchange))

    def _read_status(self):
        while True:
            version, status, reason = super()._read_status()
            if not 100 <= status < 200 or status == 101:    # 101 ends the HTTP conversation
                return version, status, reason
            http.client.parse_headers(self.fp)


class _Exchange(object):
    """One request and its answer on a connection: how long they may take, and whether any
    byte of the request may have left."""

    began = False
    _connecting = False
    _limit = _deadline = _leaving = None

    def start(self, timeout, since=None, leaving=None):
        """Before each request. ``timeout`` (seconds or None) limits all of it together, counted
        from ``since``. ``leaving()`` is called right before its first byte leaves, and can still
        stop it by raising."""
        self.began = False
        self._limit = timeout
        self._deadline = None if timeout is None else (time.monotonic() if since is None else since) + timeout
        self._leaving = leaving

    def limit_each_read(self):
        """From here on the limit is for one wait, for a body that may be long."""
        self._deadline = None

    def limit_wait(self, sock):
        sock.settimeout(self._limit if self._deadline is None else _time_left(self._deadline))

    @property
    def response_class(self):
        return functools.partial(_Answer, exchange=self)

    def connect(self):
        self._connecting = True     # asking a proxy for a tunnel sends nothing of the request
        try:
            super().connect()
        finally:
            self._connecting = False

    def send(self, data):
        if self.sock is None:
            self.connect()
        self.limit_wait(self.sock)
        if not self._connecting and not self.began:
            if self._leaving is not None:
                self._leaving()
            self.began = True
        super().send(data)


class HttpConnection(_Exchange, http.client.HTTPConnection):
    pass


class HttpsConnection(_Exchange, http.client.HTTPSConnection):
    pass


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
            surplus = [idle.pop(0)[0]] if len(idle) > MAX_IDLE_PER_HOST else []
            # Every host is looked at: one that is never asked again would keep its connections.
            for host, idle in list(self._idle.items()):
                while idle and idle[0][1] < now - IDLE_GET_S:
                    surplus.append(idle.pop(0)[0])
                if not idle:
                    del self._idle[host]
            if sum(map(len, self._idle.values())) > MAX_IDLE:
                host = min(self._idle, key=lambda host: self._idle[host][0][1])
                surplus.append(self._idle[host].pop(0)[0])
                if not self._idle[host]:
                    del self._idle[host]
        for conn in surplus:
            conn.close()

    def forget(self):
        """Drop every connection unclosed: after a fork they belong to the parent."""
        self._lock = threading.Lock()
        self._idle = {}


POOL = Pool()
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=POOL.forget)


def connect_limit(timeout):
    return CONNECT_TIMEOUT_S if timeout is None else min(CONNECT_TIMEOUT_S, timeout)


def connect(origin, timeout):
    """A new connection. Raises OSError when the server cannot be reached."""
    scheme, host, port = origin
    if scheme == "https":
        conn = HttpsConnection(host, port, timeout=connect_limit(timeout), context=tls_context())
    else:
        conn = HttpConnection(host, port, timeout=connect_limit(timeout))
    try:
        conn.connect()
    except BaseException:
        conn.close()
        raise
    return conn
