#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Contract tests, inside QGIS: a whole publish, against a stand-in of ALIGN.

    python scripts/contract_flow_qgis.py     (with QGIS' Python)

The real plugin, its panel, its tasks and its token store. Two local servers
answer for ALIGN's API and for its file store, and write down every request in
the order it came. What is proven is what those servers saw. Whether ALIGN
itself answers this way is proven by a publish on a real ALIGN, not here.

Each test names the promise of CONTRAT.md it proves (@QG-n).

Copyright (C) 2026 Geo Nova
SPDX-License-Identifier: GPL-2.0-or-later
"""
import hashlib
import http.server
import json
import os
import pathlib
import re
import sys
import tempfile
import threading
import time
import traceback
from unittest.mock import MagicMock

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import town  # noqa: E402
from qgis.core import QgsApplication, QgsNetworkAccessManager, QgsProject, QgsRasterLayer, QgsVectorLayer  # noqa: E402
from qgis.gui import QgsMapCanvas  # noqa: E402
from qgis.PyQt.QtCore import QObject, QSettings, QUrl, pyqtSlot  # noqa: E402
from qgis.PyQt.QtGui import QDesktopServices  # noqa: E402
from qgis.PyQt.QtWidgets import QMainWindow  # noqa: E402

ACCESS, REFRESH = "alg_at_contract_access", "alg_rt_contract_refresh"
ORG = {"id": "org-town", "name": "Town GIS", "role": "owner", "connector": {"allowed": True, "featureServices": False}}
TILES = "https://tiles.example.org/{z}/{x}/{y}.png"


def check(condition, message):
    if not condition:
        raise AssertionError(message)


class Align:
    """What the two servers saw, and what they are told to refuse."""

    lock = threading.Lock()
    seen = []  # (server, method, path, bearer, body)
    refuse = {}  # end of path -> (status, code, message)
    created = 0
    received = {}  # asset id -> bytes held by the store
    api = store = ""

    @classmethod
    def reset(cls):
        with cls.lock:
            cls.seen, cls.refuse, cls.received = [], {}, {}

    @classmethod
    def calls(cls, end, server="api"):
        return [c for c in cls.seen if c[0] == server and c[2].split("?")[0].endswith(end)]


class _Api(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        return

    def _answer(self, status, body):
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        return json.loads(raw) if raw else None

    def _handle(self, method):
        body = self._read()
        path = self.path.split("?")[0]
        with Align.lock:
            Align.seen.append(("api", method, path, self.headers.get("Authorization"), body))
            for end, (status, code, message) in Align.refuse.items():
                if path.endswith(end):
                    return self._answer(status, {"error": message, "code": code})
            if path.endswith("/orgs"):
                return self._answer(200, {"items": [ORG]})
            if path.endswith("/capacity"):
                return self._answer(200, {"storage": {"usedBytes": 0, "limitBytes": 10 ** 10}, "credits": {"available": 100}})
            if path.endswith("/upload-session"):
                Align.created += 1
                asset = "item-{}".format(Align.created)
                return self._answer(201, {"assetId": asset, "sessionUrl": Align.store + "/" + asset, "chunkSizeBytes": 262144})
            if path.endswith("/replace-session"):
                asset = path.split("/")[-2]
                return self._answer(201, {"assetId": asset, "transitFilename": "transit", "sessionUrl": Align.store + "/" + asset,
                                          "chunkSizeBytes": 262144, "baseGeneration": "1"})
            if path.endswith("/replace-finalize"):
                return self._answer(200, {"assetId": path.split("/")[-2], "schemaChanges": {"added": [], "removed": ["surface"], "retyped": []}})
            if path.endswith("/finalize"):
                return self._answer(200, {"assetId": path.split("/")[-2], "servableAssetId": path.split("/")[-2]})
            if path.endswith("/references"):
                return self._answer(201, {"assetId": "service-1", "created": True, "name": body.get("name")})
            if path.endswith("/from-assets"):
                return self._answer(201, {"assetId": "map-1", "name": body["name"], "skipped": [],
                                          "layers": [{"assetId": e["assetId"], "layerId": e["assetId"]} for e in body["layers"]]})
            if path.endswith("/revoke"):
                return self._answer(200, {})
        return self._answer(404, {"error": "unknown route"})

    def do_GET(self):  # noqa: N802
        self._handle("GET")

    def do_POST(self):  # noqa: N802
        self._handle("POST")


class _Store(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        return

    def do_PUT(self):  # noqa: N802
        data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        asset = self.path.strip("/")
        total = int(self.headers["Content-Range"].rsplit("/", 1)[1])
        with Align.lock:
            Align.seen.append(("store", "PUT", self.path, self.headers.get("Authorization"), len(data)))
            held = Align.received[asset] = Align.received.get(asset, b"") + data
        self.send_response(200 if len(held) >= total else 308)
        if held and len(held) < total:
            self.send_header("Range", "bytes=0-{}".format(len(held) - 1))
        self.send_header("Content-Length", "0")
        self.end_headers()


def _serve(handler):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return "http://127.0.0.1:{}".format(server.server_port)


class _Browser(QObject):
    """Stands for the user's browser: writes down what the plugin opens."""

    opened = []

    @pyqtSlot(QUrl)
    def open(self, url):
        _Browser.opened.append(url.toString())


class World:
    """The plugin loaded in a QGIS whose settings and password store are new."""

    def __init__(self, app, folder):
        self.app, self.folder = app, folder
        self.window = QMainWindow()
        self.canvas = QgsMapCanvas(self.window)
        self.canvas.resize(1000, 700)
        self.said = []
        bar = MagicMock()
        bar.pushMessage.side_effect = lambda *args, **_kw: self.said.append(" ".join(str(a) for a in args[:2]))
        iface = MagicMock()
        iface.mainWindow.return_value = self.window
        iface.mapCanvas.return_value = self.canvas
        iface.messageBar.return_value = bar
        from align_connector import classFactory

        self.plugin = classFactory(iface)
        self.plugin.initGui()

    def sign_in(self):
        from align_connector.auth import token_store

        token_store.save_session(REFRESH, ACCESS, time.time() + 3600, "someone", "datastore:publish")
        self.plugin.session.signed_in.emit()

    def wait(self, condition, what, seconds=40):
        end = time.time() + seconds
        while not condition():
            check(time.time() < end, "still waiting for " + what)
            self.app.processEvents()
            time.sleep(0.01)

    def publish(self, web_map=None, replace=None):
        """Everything the project holds, by the panel's own widgets. -> the outcomes said"""
        view = self.plugin.dock.publish
        self.plugin.dock.show_panel()
        view.refresh()
        self.wait(lambda: view.selected_org_id() == ORG["id"], "the organization")
        view.all_box.setChecked(True)
        view.webmap_box.setChecked(web_map is not None)
        if web_map:
            view.webmap_title.setText(web_map)
        outcomes, settle = [], self.plugin.dock.settle

        def keep(task, outcome):
            outcomes.append((task, outcome))
            return settle(task, outcome)

        self.plugin.dock.settle = keep
        check(view.publish_button.isEnabled(), "the button is ready: " + view.publish_button.text())
        view.publish_button.click()
        self.wait(lambda: outcomes and not self.plugin._tasks, "the publish to end")
        self.plugin.dock.settle = settle
        return outcomes

    def town_project(self):
        """Top to bottom: a service, buildings hidden, parcels, relief, a table."""
        project = QgsProject.instance()
        project.clear()
        folder = tempfile.mkdtemp(dir=self.folder)
        self.files = [
            town.write_vector(os.path.join(folder, "parcels.gpkg"), "GPKG"),
            town.write_vector(os.path.join(folder, "buildings.gpkg"), "GPKG"),
            town.write_raster(os.path.join(folder, "relief.tif")),
        ]
        table = os.path.join(folder, "owners.csv")
        pathlib.Path(table).write_text("name,town\na,b\n", encoding="utf-8")
        layers = [
            QgsRasterLayer("type=xyz&zmin=0&zmax=19&url=" + TILES.replace("{", "%7B").replace("}", "%7D"), "Basemap", "wms"),
            QgsVectorLayer(self.files[1], "Buildings", "ogr"),
            QgsVectorLayer(self.files[0], "Parcels", "ogr"),
            QgsRasterLayer(self.files[2], "Relief", "gdal"),
            QgsVectorLayer(table, "Owners", "ogr"),
        ]
        root = project.layerTreeRoot()
        for layer in layers:
            check(layer.isValid(), layer.name())
            project.addMapLayer(layer, False)
            root.addLayer(layer)
        root.findLayer(layers[1].id()).setItemVisibilityChecked(False)
        project.setCrs(layers[2].crs())
        self.canvas.setDestinationCrs(layers[2].crs())
        self.canvas.setExtent(layers[2].extent())
        return {layer.name(): layer for layer in layers}


def _digests(paths):
    return [hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest() for p in paths]


def _names(layers):
    """asset id -> the name the plugin gave it, from the catalogue calls."""
    named = {path.split("/")[-2]: body["name"] for (_s, _m, path, _a, body) in Align.calls("/finalize")}
    return [named.get(entry["assetId"], entry["assetId"]) for entry in layers]


# -- the promises ----------------------------------------------------------------
def test_a_project_becomes_a_web_map_like_it(world):
    """@QG-1 @QG-5 @QG-6 @QG-7 @QG-16"""
    layers = world.town_project()
    files, counted = _digests(world.files), layers["Parcels"].featureCount()
    outcomes = world.publish("My town")
    asked = Align.calls("/from-assets")
    check(len(asked) == 1, "one web map asked: {}".format([o.text for _t, o in outcomes]))
    body = asked[0][4]
    check(body["name"] == "My town", body["name"])
    check(_names(body["layers"]) == ["service-1", "Buildings", "Parcels", "Relief"], "the order of the Layers panel: {}".format(_names(body["layers"])))
    check([entry["visible"] for entry in body["layers"]] == [True, False, True, True], "a hidden layer is hidden on the map")
    check(all(entry.get("style") for entry in body["layers"] if "geometryType" in entry), "with their style")
    centre = town.expected_centres()
    west, east = min(x for x, _y in centre.values()), max(x for x, _y in centre.values())
    south, north = min(y for _x, y in centre.values()), max(y for _x, y in centre.values())
    x, y = body["mapView"]["center"]
    check(west < x < east and south < y < north, "opened where the canvas was: {}".format(body["mapView"]))
    # @QG-5: of a service, its address and nothing else
    reference = Align.calls("/references")[0][4]
    check(reference["url"] == TILES, reference)
    check(len(Align.calls("/upload-session")) == 3 and len(Align.received) == 3, "three files sent, none for the service")
    # @QG-6: the table is not dropped in silence
    row = next(r for r in world.plugin.dock.publish._rows if r.name == "Owners")
    check(not row.publishable and "geometry" in row.reason.lower(), row.reason)
    # @QG-7: nothing of the user's changed
    check(_digests(world.files) == files, "the files are the same bytes")
    check(layers["Parcels"].featureCount() == counted and layers["Parcels"].crs().authid() == "EPSG:2154", "and the layers too")
    # @QG-16: the store is given the file, never the token
    check(all(call[3] is None for call in Align.seen if call[0] == "store"), "no token to the file store")
    check(all(call[3] == "Bearer " + ACCESS for call in Align.seen if call[0] == "api"), "and ALIGN gets it")


def test_publishing_again_replaces_the_same_item(world):
    """@QG-12 the item keeps its identity, and the lost field is named."""
    layers = world.town_project()
    for name in ("Basemap", "Relief", "Owners", "Buildings"):
        QgsProject.instance().removeMapLayer(layers[name].id())
    world.publish()
    first = Align.calls("/finalize")[0][2].split("/")[-2]
    saved = os.path.join(world.folder, "again.qgs")
    check(QgsProject.instance().write(saved), "the project is saved")
    QgsProject.instance().clear()
    check(QgsProject.instance().read(saved), "and opened again")
    Align.reset()
    outcomes = world.publish()
    check(not Align.calls("/upload-session"), "no new item")
    check(Align.calls("/replace-finalize")[0][2].split("/")[-2] == first, "the same item, replaced")
    check("surface" in outcomes[-1][1].text, "the field that went is named: " + outcomes[-1][1].text)


def test_a_refused_publish_sends_nothing_and_says_why(world):
    """@QG-13 @QG-14 space, credits, role: refused before the first byte."""
    layers = world.town_project()
    for name in ("Basemap", "Relief", "Owners", "Buildings"):
        QgsProject.instance().removeMapLayer(layers[name].id())
    for status, code, words in ((413, "DATASTORE_QUOTA_EXCEEDED", "space|storage"), (402, "INSUFFICIENT_CREDITS", "credit"), (403, "FORBIDDEN", "role")):
        Align.reset()
        Align.refuse = {"/upload-session": (status, code, "refused")}
        task, outcome = world.publish()[-1]
        check(not [c for c in Align.seen if c[0] == "store"], "{}: a byte was sent".format(status))
        check(not Align.calls("/finalize"), "{}: something was catalogued".format(status))
        check(outcome.level != "success" and re.search(words, outcome.text, re.I), "{}: {}".format(status, outcome.text))
        check(task._workdir is None, "the temporary copy is gone")


def test_the_token_stays_in_qgis_password_store(world):
    """@QG-15 not in the project, the settings, the diagnostic, nor readable on disk."""
    # The cache of a real QGIS: it keeps the answers, each with the headers of its request.
    cached = pathlib.Path(world.folder, "cache")
    QSettings().setValue("cache/directory", str(cached))
    QgsNetworkAccessManager.instance().setupDefaultProxyAndCache()
    world.town_project()
    world.publish("My town")
    saved = os.path.join(world.folder, "shared.qgs")
    check(QgsProject.instance().write(saved), "the project is saved")
    QSettings().sync()
    settings = " ".join(str(QSettings().value(key)) for key in QSettings().allKeys())
    world.plugin._copy_diagnostic()
    diagnostic = QgsApplication.clipboard().text()
    check("ALIGN Connector diagnostic" in diagnostic, diagnostic[:80])
    places = {"the project file": pathlib.Path(saved).read_text(encoding="utf-8"), "the settings": settings, "the diagnostic": diagnostic}
    for where, text in places.items():
        check(ACCESS not in text and REFRESH not in text, "a token is in " + where)
    store = pathlib.Path(QgsApplication.qgisAuthDatabaseFilePath() if hasattr(QgsApplication, "qgisAuthDatabaseFilePath") else QgsApplication.qgisSettingsDirPath() + "qgis-auth.db")
    check(store.exists(), "QGIS's password store: {}".format(store))
    raw = store.read_bytes()
    check(ACCESS.encode() not in raw and REFRESH.encode() not in raw, "readable in QGIS's password store")

    check(cached.is_dir(), "QGIS keeps no cache here: this proves nothing")
    readable = [path.name for path in cached.rglob("*") if path.is_file() and ACCESS.encode() in path.read_bytes()]
    check(not readable, "readable in QGIS's network cache: {}".format(readable))


def test_nothing_but_align_is_contacted(world):
    """@QG-18 every address the plugin asks for is ALIGN's, or the store ALIGN named."""
    from align_connector import net

    asked, build = [], net._build

    def note(url, *args, **kwargs):
        asked.append(url)
        return build(url, *args, **kwargs)

    # Every request of the plugin is built there: contract_check.py proves it.
    net._build = note
    try:
        world.town_project()
        world.publish("My town")
    finally:
        net._build = build
    check(len(asked) > 8, "the requests are seen: {}".format(asked))
    others = [url for url in asked if not url.startswith((Align.api + "/", Align.store + "/"))]
    check(others == [], "contacted: {}".format(others))


def test_the_algorithm_publishes_as_the_panel_and_opens_no_browser(world):
    """@QG-22 same file, same style, same item."""
    from qgis.core import QgsProcessingContext, QgsProcessingFeedback

    layers = world.town_project()
    for name in ("Basemap", "Relief", "Owners", "Buildings"):
        QgsProject.instance().removeMapLayer(layers[name].id())
    world.publish()
    by_panel, bytes_by_panel = Align.calls("/finalize")[0][4], list(Align.received.values())
    Align.reset()
    _Browser.opened = []
    algorithm = QgsApplication.processingRegistry().algorithmById("align:publishlayer")
    context = QgsProcessingContext()
    context.setProject(QgsProject.instance())
    feedback = QgsProcessingFeedback()
    result, ok = algorithm.create().run(
        {"INPUT": layers["Parcels"].id(), "ORGANIZATION": "Town GIS", "VISIBILITY": 0, "SELECTED_ONLY": False, "REPLACE": False}, context, feedback)
    check(ok and result["ASSET_ID"], feedback.textLog() if hasattr(feedback, "textLog") else result)
    by_algorithm = Align.calls("/finalize")[0][4]
    for part in ("name", "style", "iso"):
        check(by_algorithm.get(part) == by_panel.get(part), "another {}: {} / {}".format(part, by_algorithm.get(part), by_panel.get(part)))
    check([len(b) for b in Align.received.values()] == [len(b) for b in bytes_by_panel], "another file")
    check(_Browser.opened == [], _Browser.opened)


def test_signing_out_ends_the_session_on_align_too(world):
    """@QG-17 and when ALIGN does not confirm, the plugin says so."""
    from align_connector.auth import token_store

    world.plugin.session.sign_out()
    revoked = [call[4] for call in Align.calls("/revoke")]
    check(revoked == [{"token": REFRESH}], "ALIGN was told: {}".format(revoked))
    check(not token_store.has_session() and token_store.access_token() is None, "and nothing is left in QGIS")
    world.sign_in()
    Align.refuse = {"/revoke": (503, None, "unavailable")}
    world.said.clear()
    world.plugin.session.sign_out()
    check(not token_store.has_session(), "forgotten here all the same")
    check(any("did not confirm" in text for text in world.said), "the user is told: {}".format(world.said))


#: As users name their folders. Windows keeps a file open: its clean-up may fail.
FOLDER = "donn\u00e9es d'\u00e9t\u00e9 "


def main():
    with tempfile.TemporaryDirectory(prefix=FOLDER, ignore_cleanup_errors=True) as folder:
        QSettings.setPath(QSettings.IniFormat if hasattr(QSettings, "IniFormat") else QSettings.Format.IniFormat,
                          QSettings.UserScope if hasattr(QSettings, "UserScope") else QSettings.Scope.UserScope, folder)
        app = QgsApplication([], True, folder)
        app.initQgis()
        QgsApplication.authManager().setMasterPassword("contract-tests-only", True)
        browser = _Browser()
        for scheme in ("http", "https"):
            QDesktopServices.setUrlHandler(scheme, browser, "open")
        Align.api, Align.store = _serve(_Api), _serve(_Store)
        from align_connector import config

        config.set_endpoints("http://127.0.0.1:9", Align.api)
        world = World(app, folder)
        failed = 0
        for name, test in [(n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)]:
            Align.reset()
            world.said.clear()
            world.sign_in()
            print("--", name)
            try:
                test(world)
                print("ok  ", name)
            except Exception:
                failed += 1
                print("FAIL", name)
                traceback.print_exc(file=sys.stdout)
        QgsProject.instance().clear()
        world.plugin.unload()
        print("\n{} failure(s)".format(failed))
        sys.stdout.flush()
    os._exit(1 if failed else 0)


if __name__ == "__main__":
    main()
