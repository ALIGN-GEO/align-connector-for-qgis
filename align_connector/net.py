# -*- coding: utf-8 -*-
"""HTTP, through QGIS' own network stack.

Everything goes through QGIS' network classes rather than ``requests`` or
``urllib``, for three reasons that all bite in the field:

* **Proxies.** GIS teams often sit behind a corporate proxy. QGIS knows about
  it; a bare ``urllib`` call does not, and fails for the users least able to
  diagnose it.
* **No dependency.** A QGIS plugin cannot ``pip install``.
* **Certificates.** QGIS' SSL configuration, including any organisational CA,
  applies without us reimplementing it.

Every request is made and read on the interface thread, whichever thread asks
(2026-12-28). A task thread hands its request over and waits. Python and Qt
each have a lock, and a network object that Python made in a task thread took
them in the other order than the rest of QGIS: with several layers leaving
together, QGIS froze for good, or closed. Qt does the transfer itself in a
thread of its own, so the interface stays free all along.

Redirects. The JSON calls to ALIGN follow a redirect within the same origin
only: the session's token, or the body that carries it, never goes elsewhere.
The chunks of an upload follow nothing: the store answers ``308`` to mean
"keep going" (TCK-2195).

Raw header names are used instead of the ``KnownHeaders`` enum: the enum moved
namespace between Qt5 and Qt6, raw headers did not.

Copyright (C) 2026 Geo Nova
SPDX-License-Identifier: GPL-2.0-or-later
"""
import collections
import json
import threading

from qgis.core import QgsNetworkAccessManager
from qgis.PyQt.QtCore import QByteArray, QCoreApplication, QEventLoop, QObject, QThread, QUrl, pyqtSignal, pyqtSlot
from qgis.PyQt.QtNetwork import QNetworkReply, QNetworkRequest

from .i18n import tr
from .qtcompat import qt_enum as _qt_enum, run_exec

#: Marker for a transport failure — no HTTP status was ever received.
NO_RESPONSE = 0


class HttpResult:
    """A response reduced to what a caller actually decides on."""

    def __init__(self, status, body, error=None, headers=None):
        self.status = status
        self.body = body if body is not None else {}
        self.error = error
        #: Response headers, lower-cased. Needed by resumable uploads, where the
        #: store reports what it holds in `Range` rather than in a body.
        self.headers = headers or {}

    @property
    def ok(self):
        return 200 <= self.status < 300

    def message(self, fallback=None):
        """The most useful sentence we can show a human.

        ALIGN returns structured errors; OAuth endpoints use RFC 6749's
        ``error_description``. Falling back to a generic sentence beats showing
        a raw payload.
        """
        if isinstance(self.body, dict):
            for key in ("message", "error_description"):
                value = self.body.get(key)
                if isinstance(value, str) and value.strip():
                    return value
        return self.error or fallback or tr("The request failed.")

    def code(self):
        """The machine-readable error code, when the server sent one."""
        if isinstance(self.body, dict):
            value = self.body.get("error")
            if isinstance(value, str):
                return value
        return None


def _build(url, bearer=None, content_type=None, extra_headers=None, redirects="SameOriginRedirectPolicy"):
    request = QNetworkRequest(QUrl(url))
    if content_type:
        request.setRawHeader(b"Content-Type", content_type.encode("ascii"))
    request.setRawHeader(b"Accept", b"application/json")
    if bearer:
        request.setRawHeader(b"Authorization", "Bearer {}".format(bearer).encode("ascii"))
    for name, value in (extra_headers or {}).items():
        request.setRawHeader(name.encode("ascii"), str(value).encode("utf-8"))
    request.setAttribute(
        _qt_enum(QNetworkRequest, "Attribute", "RedirectPolicyAttribute"),
        _qt_enum(QNetworkRequest, "RedirectPolicy", redirects),
    )
    # QGIS's cache writes an answer to disk with the headers of its request:
    # the token would be readable there.
    request.setAttribute(_qt_enum(QNetworkRequest, "Attribute", "CacheSaveControlAttribute"), False)
    request.setAttribute(
        _qt_enum(QNetworkRequest, "Attribute", "CacheLoadControlAttribute"),
        _qt_enum(QNetworkRequest, "CacheLoadControl", "AlwaysNetwork"),
    )
    return request


def _headers_of(reply):
    """Response headers, lower-cased."""
    headers = {}
    for name in reply.rawHeaderList():
        key = bytes(name).decode("latin-1").lower()
        headers[key] = bytes(reply.rawHeader(name)).decode("latin-1")
    return headers


def _reduce(status, headers, raw, failed, error_message):
    """Reduce one answer to an :class:`HttpResult`.

    A transport failure with no status at all is the only case reported as an
    error: a 4xx or 5xx carries a status, and the status is the verdict. An
    object store's bare 200 with no body is a success, not an unparseable
    response.
    """
    payload = None
    if raw:
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            payload = None
    if failed and status == NO_RESPONSE:
        return HttpResult(NO_RESPONSE, None, error_message or tr("Network error"), headers)
    return HttpResult(status, payload, None, headers)


def _read(reply):
    status = reply.attribute(_qt_enum(QNetworkRequest, "Attribute", "HttpStatusCodeAttribute")) or NO_RESPONSE
    failed = reply.error() != _qt_enum(QNetworkReply, "NetworkError", "NoError")
    return _reduce(status, _headers_of(reply), bytes(reply.readAll()), failed, reply.errorString())


class _Exchange(object):
    """One request and, once ``done`` is set, its answer."""

    def __init__(self, verb, url, body=None, **request):
        self.verb, self.url, self.body, self.request = verb, url, body, request
        self.done = threading.Event()
        self.result = None
        self.loop = None

    def end(self, result):
        self.result = result
        self.done.set()
        if self.loop is not None:
            self.loop.quit()


class _Courier(QObject):
    """Makes the requests, on the interface thread, for every thread."""

    #: Without argument on purpose: Qt has nothing of Python's to copy between
    #: two threads. The exchanges wait in ``_waiting``.
    asked = pyqtSignal()

    def __init__(self):
        super().__init__()
        self._waiting = collections.deque()
        self._running = {}
        self.closing = False
        self.asked.connect(self._send_waiting)
        QCoreApplication.instance().aboutToQuit.connect(self._close)

    def carry(self, exchange):
        """Block the caller until the exchange has its answer. Any thread."""
        if QThread.currentThread() == self.thread():
            self._send(exchange)
            if not exchange.done.is_set():
                # The user waits, as with any blocking call: no click meanwhile.
                exchange.loop = QEventLoop()
                run_exec(exchange.loop, _qt_enum(QEventLoop, "ProcessEventsFlag", "ExcludeUserInputEvents"))
        else:
            self._waiting.append(exchange)
            self.asked.emit()
            # QGIS ends its network silences itself (its own timeout), so the
            # answer always comes; except from a QGIS that is closing.
            while not exchange.done.wait(0.25):
                if self.closing:
                    exchange.end(_no_answer())
        return exchange.result

    @pyqtSlot()
    def _send_waiting(self):
        while self._waiting:
            self._send(self._waiting.popleft())

    def _send(self, exchange):
        try:
            request = _build(exchange.url, **exchange.request)
            manager = QgsNetworkAccessManager.instance()
            if exchange.verb == "get":
                reply = manager.get(request)
            else:
                reply = getattr(manager, exchange.verb)(request, QByteArray(exchange.body))
        except Exception as exc:  # noqa: BLE001 — a caller is waiting: it gets an answer, whatever happened
            exchange.end(HttpResult(NO_RESPONSE, None, str(exc) or tr("Network error")))
            return
        self._running[exchange] = reply
        reply.finished.connect(lambda: self._finish(exchange))
        if reply.isFinished():
            self._finish(exchange)

    def _finish(self, exchange):
        reply = self._running.pop(exchange, None)
        if reply is None:
            return
        try:
            result = _read(reply)
            reply.deleteLater()
        except Exception as exc:  # noqa: BLE001 — same reason
            result = HttpResult(NO_RESPONSE, None, str(exc) or tr("Network error"))
        exchange.end(result)

    @pyqtSlot()
    def _close(self):
        self.closing = True
        for exchange in list(self._running):
            self._running.pop(exchange).abort()
            exchange.end(_no_answer())


def wait_for(event):
    """Wait for another thread's event. That thread may need the interface
    thread for its own requests, so this one keeps serving them meanwhile."""
    courier = _the_courier()
    if QThread.currentThread() == courier.thread():
        while not event.is_set() and not courier.closing:
            QCoreApplication.processEvents(_qt_enum(QEventLoop, "ProcessEventsFlag", "ExcludeUserInputEvents"), 50)
            event.wait(0.01)
    else:
        while not event.wait(0.25) and not courier.closing:
            pass


def _no_answer():
    return HttpResult(NO_RESPONSE, None, tr("Network error"))


_courier = None
_courier_lock = threading.Lock()


def _the_courier():
    global _courier
    with _courier_lock:
        if _courier is None:
            courier = _Courier()
            courier.moveToThread(QCoreApplication.instance().thread())
            _courier = courier
    return _courier


def post_json(url, payload, bearer=None):
    """POST a JSON document and read a JSON answer."""
    body = json.dumps(payload).encode("utf-8")
    return _the_courier().carry(_Exchange("post", url, body, bearer=bearer, content_type="application/json"))


def get_json(url, bearer=None):
    """GET a JSON document."""
    return _the_courier().carry(_Exchange("get", url, bearer=bearer))


def put_bytes(url, data, headers=None):
    """PUT raw bytes to an **opaque** URL, with the headers the API handed back.

    The URL and its headers come from ALIGN and are never constructed here:
    that is what keeps the plugin working whichever object store sits behind
    the platform (ADR-0045). Presuming a provider — a header prefix, a query
    parameter — would tie every installed copy to today's infrastructure.
    """
    return _the_courier().carry(
        _Exchange("put", url, data, extra_headers=headers or {}, redirects="ManualRedirectPolicy")
    )
