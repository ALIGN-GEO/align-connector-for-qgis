#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Prove, in a real QGIS, that task threads can ask the network together.

    QT_QPA_PLATFORM=offscreen python3 scripts/smoke_net_qgis.py

Several layers leave at once, each from a task thread. Requests made in those
threads froze QGIS, or closed it, within seconds of this very exercise
(2026-12-28); ``net`` now makes them all on the interface thread. Checked too:

* a redirect inside ALIGN is followed; one to another origin is not, and that
  origin never sees the token nor the body that carries one;
* a ``308`` from the store is an answer, not a redirect;
* a call made from the interface thread answers as well;
* a sign-in cancelled while ALIGN exchanges the code does not freeze QGIS;
* a QGIS that closes frees the threads that wait.

Contract (CONTRAT.md): @QG-11 @QG-16

Copyright (C) 2026 Geo Nova
SPDX-License-Identifier: GPL-2.0-or-later
"""
import faulthandler
import http.server
import os
import pathlib
import sys
import threading
import time

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
faulthandler.enable()

from qgis.core import QgsApplication, QgsNetworkAccessManager, QgsTask  # noqa: E402

from align_connector import net  # noqa: E402

SECONDS = 10
REQUESTS_PER_TASK = 8
seen = []
elsewhere = []


def check(condition, message):
    if not condition:
        raise AssertionError(message)


class _Quiet(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        return

    def _answer(self, status, headers=(), body=b"{}"):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _Align(_Quiet):
    other = ""

    def _any(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        seen.append((self.command, self.path, self.headers.get("Authorization")))
        if self.path == "/moved":
            return self._answer(307, [("Location", "/arrived")])
        if self.path == "/away":
            return self._answer(307, [("Location", _Align.other + "/stolen")])
        if self.path == "/chunk":
            return self._answer(308, [("Range", "bytes=0-9")], b"")
        if self.path == "/token":
            time.sleep(1)
            return self._answer(200, body=b'{"refresh_token": "rt", "access_token": "at"}')
        if self.path == "/silent":
            time.sleep(8)
        return self._answer(200, body=b'{"path": "%s"}' % self.path.encode())

    do_GET = do_POST = do_PUT = _any


class _Elsewhere(_Quiet):
    def _any(self):
        elsewhere.append((self.command, self.path, self.headers.get("Authorization")))
        self._answer(200)

    do_GET = do_POST = do_PUT = _any


def _serve(handler):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return "http://127.0.0.1:{}".format(server.server_port)


class _Ask(QgsTask):
    """Runs one function in a task thread and keeps what it answered."""

    def __init__(self, function):
        super().__init__("ask")
        self.function, self.answer, self.over = function, None, False

    def run(self):
        try:
            self.answer = self.function()
        except Exception as exc:  # noqa: BLE001 — said by the check that reads it
            self.answer = exc
        self.over = True
        return True


def in_a_task(app, function, seconds=20):
    task = _Ask(function)
    QgsApplication.taskManager().addTask(task)
    end = time.time() + seconds
    while not task.over:
        check(time.time() < end, "the task never ended")
        app.processEvents()
        time.sleep(0.002)
    return task.answer


def test_redirects_keep_the_token_at_home(app, align):
    for ask in (lambda function: in_a_task(app, function), lambda function: function()):
        answer = ask(lambda: net.get_json(align + "/moved", bearer="secret"))
        check(answer.ok and answer.body == {"path": "/arrived"}, (answer.status, answer.body, answer.error))
        check(seen[-1] == ("GET", "/arrived", "Bearer secret"), seen[-1])
        answer = ask(lambda: net.post_json(align + "/away", {"refresh_token": "secret"}, bearer="secret"))
        check(not answer.ok, "a redirect elsewhere is not an answer")
        answer = ask(lambda: net.put_bytes(align + "/chunk", b"0123456789", {"Content-Range": "bytes 0-9/20"}))
        check(answer.status == 308 and answer.headers["range"] == "bytes=0-9", (answer.status, answer.headers))
    check(elsewhere == [], elsewhere)


def test_many_tasks_ask_together(app, align):
    # The signer of the service layers is called for every request QGIS makes.
    signer = QgsNetworkAccessManager.setRequestPreprocessor(lambda _request: None)

    def ask(index):
        answers = []
        for _ in range(REQUESTS_PER_TASK):
            answers.append(net.put_bytes(align + "/put", b"x" * 1000) if index % 2 else net.post_json(align + "/post", {}))
        return all(answer.ok for answer in answers)

    # Should it freeze again: every thread's stack, then a failure, not a hung CI.
    faulthandler.dump_traceback_later(SECONDS + 30, exit=True)
    end, live, over, count = time.time() + SECONDS, [], [], 0
    while live or time.time() < end:
        over += [task for task in live if task.over]
        live = [task for task in live if not task.over]
        while len(live) < 4 and time.time() < end:
            count += 1
            live.append(_Ask(lambda index=count: ask(index)))
            QgsApplication.taskManager().addTask(live[-1])
        app.processEvents()
        time.sleep(0.002)
    faulthandler.cancel_dump_traceback_later()
    QgsNetworkAccessManager.removeRequestPreprocessor(signer)
    check(over and all(task.answer is True for task in over), [task.answer for task in over if task.answer is not True][:3])
    print("    {} requests from {} tasks".format(len(over) * REQUESTS_PER_TASK, len(over)))


def test_a_sign_in_cancelled_during_the_exchange_does_not_freeze(app, align):
    from align_connector import config
    from align_connector.auth import session as session_module

    class Approved(object):
        """The browser came back at once; ALIGN is slow to exchange the code."""

        redirect_uri = "http://127.0.0.1/callback"

        def __init__(self, expected_state):
            return

        def start(self):
            return

        def wait(self):
            return {"code": "c"}

        close = cancel = start

    kept, threads = [], []
    session_module.LoopbackReceiver = Approved
    session_module.QDesktopServices = type("Browser", (object,), {"openUrl": staticmethod(lambda _url: True)})
    session_module.token_store.ensure_unlocked = lambda: None
    session_module.token_store.save_session = lambda **session: (kept.append(session), threads.append(threading.get_ident()))
    config.token_endpoint = lambda: align + "/token"
    config.revoke_endpoint = lambda: align + "/revoke"
    session = session_module.AlignSession()
    faulthandler.dump_traceback_later(20, exit=True)
    session.sign_in()
    while not any(path == "/token" for _verb, path, _bearer in seen):
        app.processEvents()
    begun = time.time()
    session.cancel_sign_in()
    check(time.time() - begun < 0.5, "Cancel answers at once")
    while not any(path == "/revoke" for _verb, path, _bearer in seen) or session_module._leaving:
        app.processEvents()
        time.sleep(0.01)
    faulthandler.cancel_dump_traceback_later()
    check(not kept and session.pending_url is None, "a grant given up is returned to ALIGN, never kept")

    done = []
    session.prime_signer = lambda: None
    session.signed_in.connect(lambda: done.append(True))
    session.sign_in()
    while not done:
        app.processEvents()
        time.sleep(0.01)
    check(len(kept) == 1 and threads == [threading.get_ident()], "the session is written from the interface thread")


def test_closing_frees_the_waiting_threads(app, align):
    answers = []
    waiting = threading.Thread(target=lambda: answers.append(net.get_json(align + "/silent")))
    waiting.start()
    end = time.time() + 1
    while time.time() < end:
        app.processEvents()
    check(not answers, "still waiting")
    net._the_courier()._close()
    waiting.join(3)
    check(answers and answers[0].status == net.NO_RESPONSE, "the thread was freed")


def main():
    app = QgsApplication([], False)
    app.initQgis()
    align, _Align.other = _serve(_Align), _serve(_Elsewhere)
    tests = (test_redirects_keep_the_token_at_home, test_many_tasks_ask_together,
             test_a_sign_in_cancelled_during_the_exchange_does_not_freeze, test_closing_frees_the_waiting_threads)
    for test in tests:
        test(app, align)
        print("ok  {}".format(test.__name__))
    print("{} checks passed".format(len(tests)), flush=True)
    os._exit(0)  # the last test left the plugin's network closed


if __name__ == "__main__":
    main()
