#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""The user's first half hour, in a QGIS with its window open.

    python scripts/smoke_desktop_qgis.py     (with QGIS' Python)
    ALIGN_SHOTS=folder ...                   also keeps pictures of the window

The other scripts load the plugin in a bare Qt application. This one starts
the QGIS program itself, twice, on a new profile, and clicks the plugin's own
buttons: install the zip, sign in through the computer's browser, open a
project, publish it with its web map, open the map, publish again, close QGIS,
open it again still signed in, sign out.

ALIGN is a local stand-in, and its consent page approves by itself. An account
on the real ALIGN is what this cannot prove. CI runs it on Windows. On Linux it
needs a display: ``xvfb-run python3 scripts/smoke_desktop_qgis.py``.

Copyright (C) 2026 Geo Nova
SPDX-License-Identifier: GPL-2.0-or-later
"""
import base64
import glob
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import traceback
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlencode, urlparse

HERE = pathlib.Path(__file__).resolve().parent
ORDER = "ALIGN_DESKTOP_ORDER"
MASTER = "desktop-tests-only"


# -- inside QGIS: a user -----------------------------------------------------------
class User:
    """Clicks what a user clicks, and writes down what the screen says."""

    def __init__(self, order, iface):
        from qgis.PyQt.QtCore import QTimer
        from qgis.PyQt.QtWidgets import QApplication

        self.order, self.app, self.iface = order, QApplication.instance(), iface
        self.told = {"dialogs": [], "steps": [], "error": None}
        self.watch = QTimer()
        self.watch.timeout.connect(self._answer_dialog)
        self.watch.start(300)
        self.start = QTimer()
        self.start.timeout.connect(self._sit_down)
        self.start.start(2000)

    def _sit_down(self):
        """This starts before QGIS has a window: a dialog can come that early."""
        if self.app.activeModalWidget() or not self.iface.mainWindow().isVisible():
            return
        self.start.stop()
        self.visit()

    def initGui(self):  # noqa: N802 — name imposed by the QGIS plugin API
        pass

    def unload(self):
        pass

    def _answer_dialog(self):
        """QGIS's own dialogs block it: the master password is typed, others are noted and closed."""
        from qgis.PyQt.QtWidgets import QLineEdit

        dialog = self.app.activeModalWidget()
        if dialog is None:
            return
        fields = [f for f in dialog.findChildren(QLineEdit) if f.isVisible() and "aster" in f.objectName()]
        text = getattr(dialog, "text", lambda: "")()
        self.told["dialogs"].append("{}: {}".format(dialog.windowTitle(), text or [f.objectName() for f in fields]))
        self.picture("dialog-{}".format(len(self.told["dialogs"])))
        for field in fields:
            field.setText(MASTER)
        # Any other dialog gets a no: a test never accepts what it did not expect.
        dialog.accept() if fields else dialog.reject()

    def wait(self, condition, what, seconds=60):
        end, longest = time.time() + seconds, 0.0
        while not condition():
            if time.time() > end:
                raise AssertionError("still waiting for " + what)
            before = time.time()
            self.app.processEvents()
            longest = max(longest, time.time() - before)
            time.sleep(0.01)
        return longest

    def pause(self, seconds):
        end = time.time() + seconds
        self.wait(lambda: time.time() > end, "a pause", seconds + 30)

    def picture(self, name):
        folder = self.order.get("shots")
        if folder:
            screen = (self.app.activeModalWidget() or self.iface.mainWindow()).grab()
            screen.scaledToWidth(1100).save(os.path.join(folder, "{}-{}.jpg".format(self.order["part"], name)), "JPG", 50)

    def step(self, name, **facts):
        self.pause(1.5)
        self.picture(name)
        self.told["steps"].append(dict(facts, name=name))

    def button(self):
        """The ALIGN button of the toolbar."""
        import qgis.utils

        plugin = qgis.utils.plugins.get("align_connector")
        return getattr(plugin, "_button", None)

    def plugin(self):
        import qgis.utils

        return qgis.utils.plugins["align_connector"]

    def publish(self):
        dock = self.plugin().dock
        view = dock.publish
        dock.tabs.setCurrentWidget(view)
        view.refresh()
        self.wait(lambda: view.selected_org_id(), "the organization")
        view.all_box.setChecked(True)
        view.webmap_box.setChecked(True)
        said = view.publish_button.text()
        self.pause(1)
        self.picture("ready")
        known = len(dock.activity.history)
        view.publish_button.click()
        longest = self.wait(lambda: len(dock.activity.history) >= known + 5 and not self.plugin()._tasks, "the publish to end", 120)
        return {"button": said, "longest_freeze": round(longest, 2), "rows": [[r["title"], r["level"], r["text"]] for r in dock.activity.history[: len(dock.activity.history) - known]]}

    def first_visit(self):
        import pyplugin_installer

        pyplugin_installer.instance().installFromZipFile(self.order["zip"])
        self.wait(self.button, "the ALIGN button")
        self.step("installed", tip=self.button().toolTip())

        from align_connector import config

        config.set_endpoints(self.order["align"], self.order["align"])
        plugin = self.plugin()
        self.button().click()
        self.wait(plugin.dock.isVisible, "the ALIGN panel")
        label = plugin.dock.sign_button.text()
        plugin.dock.sign_button.click()
        self.wait(plugin.session.is_signed_in, "the sign-in through the browser", 120)
        self.step("signed-in", button=label, account=plugin.dock.account.text())

        self.iface.addProject(self.order["project"])
        self.wait(lambda: len(self.iface.mapCanvas().layers()) >= 3, "the project")
        self.iface.zoomFull()
        self.step("project")
        self.step("published", **self.publish())
        row = next(r for r, _org, link in plugin.dock.activity._rows.values() if link is config.web_map_url)
        row.open_button.click()
        self.pause(6)
        self.step("map-opened", button=row.open_button.text())
        self.step("published-again", **self.publish())
        self.iface.actionSaveProject().trigger()
        self.pause(1)

    def second_visit(self):
        self.wait(self.button, "the ALIGN button")
        plugin = self.plugin()
        self.button().click()
        self.wait(plugin.dock.isVisible, "the ALIGN panel")
        still = plugin.session.is_signed_in()
        self.step("reopened", signed_in=still, account=plugin.dock.account.text())
        plugin.dock.sign_button.click()
        self.wait(lambda: not plugin.session.is_signed_in(), "the sign-out")
        self.step("signed-out", button=plugin.dock.sign_button.text())

    def visit(self):
        self.iface.mainWindow().resize(1580, 860)
        try:
            self.first_visit() if self.order["part"] == 1 else self.second_visit()
        except Exception:
            self.told["error"] = traceback.format_exc()
            self.picture("error")
        from qgis.core import QgsProject

        # Saved already; QGIS would ask about layers kept in a temporary folder.
        QgsProject.instance().clear()
        pathlib.Path(self.order["told"]).write_text(json.dumps(self.told), encoding="utf-8")
        self.iface.actionExit().trigger()


# -- outside: ALIGN, and what is checked ---------------------------------------------
def _stand_in():
    """ALIGN as the contract tests know it, plus its consent page and its web map page."""
    import contract_flow_qgis as flow

    class Api(flow._Api):
        challenge = None
        pages = []

        def do_GET(self):  # noqa: N802
            asked = urlparse(self.path)
            query = {k: v[0] for k, v in parse_qs(asked.query).items()}
            if asked.path == "/oauth/authorize":
                Api.pages.append((asked.path, self.headers.get("User-Agent"), query))
                Api.challenge = query["code_challenge"]
                self.send_response(302)
                self.send_header("Location", query["redirect_uri"] + "?" + urlencode({"code": "a-code", "state": query["state"]}))
                self.end_headers()
            elif asked.path.startswith("/app/"):
                Api.pages.append((asked.path, self.headers.get("User-Agent"), query))
                self._answer(200, {"page": "the web map"})
            else:
                self._handle("GET")

        def do_POST(self):  # noqa: N802
            if not self.path.endswith("/oauth/token"):
                return self._handle("POST")
            body = self._read()
            proof = base64.urlsafe_b64encode(hashlib.sha256(body["code_verifier"].encode()).digest()).rstrip(b"=").decode()
            if proof != Api.challenge or body["code"] != "a-code":
                return self._answer(400, {"error": "invalid_grant"})
            self._answer(200, {"access_token": flow.ACCESS, "refresh_token": flow.REFRESH, "expires_in": 3600,
                               "scope": "datastore:publish features:read features:write"})

    flow.Align.store = flow._serve(flow._Store)
    flow.Align.api = flow._serve(Api)
    return flow, Api


def _program():
    """The QGIS that goes with this Python."""
    if os.name == "nt":
        return sorted(glob.glob(os.path.join(os.environ["OSGEO4W_ROOT"], "bin", "qgis*-bin.exe")))[0]
    return "qgis"


def _visit(part, folder, order):
    told = os.path.join(folder, "told-{}.json".format(part))
    environment = dict(os.environ, QT_QPA_PLATFORM="windows" if os.name == "nt" else "xcb", QGIS_PLUGINPATH=order["user"])
    environment[ORDER] = json.dumps(dict(order, part=part, told=told))
    command = [_program(), "--nologo", "--noversioncheck", "--profiles-path", os.path.join(folder, "profile")]
    with open(os.path.join(folder, "qgis-{}.log".format(part)), "wb") as log:
        process = subprocess.Popen(command, env=environment, stdout=log, stderr=log)
        try:
            process.wait(300)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                shot = os.path.join(order["shots"], "timeout-{}.jpg".format(part))
                subprocess.run([os.path.join(os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe"), "-NoProfile", "-Command", "Add-Type -A System.Windows.Forms,System.Drawing; $b=New-Object Drawing.Bitmap 1600,900; [Drawing.Graphics]::FromImage($b).CopyFromScreen(0,0,0,0,$b.Size); $b.Save('{}',[Drawing.Imaging.ImageFormat]::Jpeg)".replace("{}", shot.replace("'", "''"))])
            process.kill()
            process.wait()
    if not os.path.exists(told):
        raise AssertionError("QGIS said nothing:\n" + pathlib.Path(log.name).read_text(encoding="utf-8", errors="replace")[-3000:])
    answer = json.loads(pathlib.Path(told).read_text(encoding="utf-8"))
    print(json.dumps(answer, indent=1, ensure_ascii=False))
    if answer["error"]:
        raise AssertionError(answer["error"])
    return {s["name"]: s for s in answer["steps"]}


def main():
    # TEMPORARY: the pictures of the stand-in, printed in the log.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as shots:
        os.environ["ALIGN_SHOTS"] = shots
        code = 0
        try:
            _main()
        except BaseException:
            traceback.print_exc()
            code = 1
        for name in sorted(os.listdir(shots)):
            data = base64.b64encode(pathlib.Path(shots, name).read_bytes()).decode()
            print("PICTURE", name)
            for at in range(0, len(data), 4000):
                print("PIC:" + data[at:at + 4000])
        sys.stdout.flush()
    os._exit(code)


def _main():
    sys.path.insert(0, str(HERE))
    import package
    import town

    flow, api = _stand_in()
    check, seen = flow.check, flow.Align
    with tempfile.TemporaryDirectory(prefix=town.FOLDER, ignore_cleanup_errors=True) as folder, tempfile.TemporaryDirectory() as plugins:
        from qgis.core import QgsApplication, QgsProject

        app = QgsApplication([], True, folder)
        app.initQgis()
        package.DIST = pathlib.Path(folder)
        flow.World.town_project(SimpleNamespace(folder=folder, canvas=MagicMock()))
        project = os.path.join(folder, "ma ville.qgz")
        check(QgsProject.instance().write(project), "the project is saved")
        QgsProject.instance().clear()
        order = {"zip": str(package.build(package.read_metadata()["version"])), "align": seen.api, "project": project, "user": plugins,
                 "shots": os.environ.get("ALIGN_SHOTS")}

        # French as the Options dialog of QGIS sets it, whatever this computer speaks.
        settings = pathlib.Path(folder, "profile", "profiles", "default", "QGIS", "QGIS3.ini")
        settings.parent.mkdir(parents=True)
        settings.write_text("[locale]\noverrideFlag=true\nuserLocale=fr\n\n[PythonPlugins]\na_user=true\n", encoding="utf-8")

        # The user is a plugin too. QGIS loads this extra folder first: a dialog can come as early as ALIGN's start.
        user = pathlib.Path(order["user"], "a_user")
        user.mkdir(parents=True)
        (user / "metadata.txt").write_text("[general]\nname=A user\nqgisMinimumVersion=3.22\nversion=1\nauthor=tests\nemail=none\ndescription=tests\nabout=tests\n", encoding="ascii")
        (user / "__init__.py").write_text("import sys\nsys.path.insert(0, {})\nfrom smoke_desktop_qgis import classFactory  # noqa\n".format(ascii(str(HERE))), encoding="ascii")

        first = _visit(1, folder, order)
        check(first["signed-in"]["button"] == "Se connecter", "the panel speaks French")
        pages = {path: (agent, query) for path, agent, query in api.pages}
        check("/oauth/authorize" in pages, "the browser opened the consent page")
        levels = [level for step in ("published", "published-again") for _t, level, _x in first[step]["rows"]]
        check(levels and set(levels) == {"success"}, "everything published: {}".format(levels))
        check(len(seen.calls("/upload-session")) == 3, "three files sent the first time: {}".format(len(seen.calls("/upload-session"))))
        check(len(seen.calls("/replace-finalize")) == 3, "and replaced the second time, not added")
        check(pages.get("/app/org-town/map-viewer", (0, {}))[1].get("webmap") == "map-1", "the browser opened the web map: {}".format(list(pages)))
        print("the browser:", pages["/oauth/authorize"][0])

        second = _visit(2, folder, order)
        check(second["reopened"]["signed_in"], "still signed in after QGIS was closed")
        check(seen.calls("/revoke"), "signing out tells ALIGN")
        print("\n0 failure(s)")


def classFactory(iface):  # noqa: N802 — name imposed by the QGIS plugin API
    return User(json.loads(os.environ[ORDER]), iface)


if __name__ == "__main__":
    main()
