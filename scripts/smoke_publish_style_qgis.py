#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Prove, inside QGIS, what a publish reads from real QGIS objects (PH-37, PH-38).

    python scripts/smoke_publish_style_qgis.py     (with QGIS' Python)

The stand-ins of ``smoke_symbology.py`` and ``smoke_raster.py`` answer by
method name; they cannot own a C++ object, nor carry a coordinate system the
way a raster provider does. Two defects hid there (recette of
ALIGN-GEO/align-connector-for-qgis#1):

* an SVG marker's colour read from a symbol layer whose cloned symbol was
  already freed came back black: a red marker must arrive red, alone or in
  categories, and a pattern must get its colour written;
* a JPEG and its world file, with the system set on the layer in QGIS (the
  files carry none), must be written as a GeoTIFF in that system, not without
  one (ALIGN then placed it in the Netherlands).

Contract (CONTRAT.md): @QG-9

Copyright (C) 2026 Geo Nova
SPDX-License-Identifier: GPL-2.0-or-later
"""
import errno
import gc
import os
import pathlib
import shutil
import sys
import tempfile
import threading

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from osgeo import gdal, osr  # noqa: E402
from qgis.core import (  # noqa: E402
    QgsApplication,
    QgsCategorizedSymbolRenderer,
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsField,
    QgsFillSymbol,
    QgsGeometry,
    QgsGradientFillSymbolLayer,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
    QgsRendererCategory,
    QgsSimpleLineSymbolLayer,
    QgsSingleSymbolRenderer,
    QgsSVGFillSymbolLayer,
    QgsSvgMarkerSymbolLayer,
    QgsVectorFileWriter,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QVariant  # noqa: E402
from qgis.PyQt.QtGui import QColor  # noqa: E402

from align_connector.publish import exporter, guard, raster, symbology  # noqa: E402

SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
    '<circle cx="12" cy="12" r="9" fill="param(fill) #000000" stroke="param(outline) #232323" '
    'stroke-width="param(outline-width) 1"/></svg>'
)


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def marker(path, color):
    layer = QgsSvgMarkerSymbolLayer(path, 6.0)
    layer.setFillColor(QColor(color))
    layer.setStrokeColor(QColor("#111111"))
    symbol = QgsMarkerSymbol()
    symbol.changeSymbolLayer(0, layer)
    return symbol


def test_a_red_svg_marker_arrives_red(workdir):
    path = os.path.join(workdir, "pin.svg")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(SVG)

    points = QgsVectorLayer("Point?crs=EPSG:4326&field=zone:string", "points", "memory")
    points.setRenderer(QgsSingleSymbolRenderer(marker(path, "#ff0000")))
    gc.collect()
    style = symbology.convert(points).style
    check(style["images"]["markerColor"] == "#ff0000", ("single symbol", style["images"].get("markerColor")))
    check(style["paint"]["circle-color"] == "#ff0000", style["paint"])

    categories = [
        QgsRendererCategory("A", marker(path, "#ff0000"), "A"),
        QgsRendererCategory("B", marker(path, "#00aa00"), "B"),
    ]
    points.setRenderer(QgsCategorizedSymbolRenderer("zone", categories))
    gc.collect()
    style = symbology.convert(points).style
    check(style["images"]["markerColor"] == "#ff0000", ("categorized", style["images"].get("markerColor")))
    check('stroke="#111111"' in style["images"]["markerSvg"], "the outline is written from the live layer")

    fill = QgsSVGFillSymbolLayer(path, 5.0, 0.0)
    fill.setSvgFillColor(QColor("#1d4ed8"))
    symbol = QgsFillSymbol()
    symbol.changeSymbolLayer(0, fill)
    polygons = QgsVectorLayer("Polygon?crs=EPSG:4326", "polygons", "memory")
    polygons.setRenderer(QgsSingleSymbolRenderer(symbol))
    gc.collect()
    pattern = symbology.convert(polygons).style["images"]["fillPatternSvg"]
    check('fill="#1d4ed8"' in pattern, pattern[:200])


def test_a_jpeg_and_its_world_file_keep_the_system_set_in_qgis(workdir):
    source = gdal.GetDriverByName("MEM").Create("", 40, 30, 3, gdal.GDT_Byte)
    for band in range(1, 4):
        source.GetRasterBand(band).Fill(120)
    source.SetGeoTransform((651000.0, 2.5, 0.0, 6863000.0, 0.0, -2.5))
    jpeg = os.path.join(workdir, "ortho.jpg")
    gdal.GetDriverByName("JPEG").CreateCopy(jpeg, source, options=["WORLDFILE=YES"])
    source = None
    for leftover in ("ortho.jpg.aux.xml",):
        with_path = os.path.join(workdir, leftover)
        if os.path.exists(with_path):
            os.remove(with_path)
    os.replace(os.path.join(workdir, "ortho.wld"), os.path.join(workdir, "ortho.jgw"))

    layer = QgsRasterLayer(jpeg, "Ortho", "gdal")
    check(layer.isValid(), "the JPEG opens in QGIS")
    layer.setCrs(QgsCoordinateReferenceSystem("EPSG:2154"))
    result = raster.export_raster(layer)
    written = gdal.Open(result.path)
    srs = osr.SpatialReference(wkt=written.GetProjection())
    srs.AutoIdentifyEPSG()
    check(srs.GetAuthorityCode(None) == "2154", ("the GeoTIFF is in Lambert-93", written.GetProjection()[:120]))
    origin = written.GetGeoTransform()
    check(abs(origin[0] - 651000.0) < 0.01 and abs(origin[3] - 6863000.0) < 0.01, origin)
    written = None
    del layer


def test_real_symbols_read_the_same_on_qt5_and_qt6(workdir):
    # PyQt6 enums equal no number: "no brush" read as a full fill, a solid line
    # as a dashed one. And a symbol layer without a fill colour answers an
    # invalid one, that read as black.
    def style_of(geometry, one):
        layer = QgsVectorLayer("{}?crs=EPSG:4326".format(geometry), "x", "memory")
        layer.setRenderer(QgsSingleSymbolRenderer(one))
        result = symbology.convert(layer)
        return result.style, " ".join(result.report)

    def filled(symbol_layer):
        # QGIS 3.22 crashes on a symbol built from a list of temporary layers.
        symbol = QgsFillSymbol()
        symbol.changeSymbolLayer(0, symbol_layer)
        return symbol

    fill, line = QgsFillSymbol.createSimple, QgsLineSymbol.createSimple
    style, said = style_of("Polygon", fill({"color": "#2a9d8f", "style": "no", "outline_color": "#d62828", "outline_width": "1"}))
    check(style["paint"]["fill-opacity"] == 0.0 and style["outline"]["color"] == "#d62828", ("outline only", style))
    style, said = style_of("Polygon", fill({"color": "#2a9d8f", "outline_style": "no"}))
    check(style["outline"]["width"] == 0 and not style["outline"]["enabled"], ("no outline, or ALIGN draws its blue one", style))
    style, said = style_of("Polygon", fill({"color": "#2a9d8f", "style": "b_diagonal"}))
    check("hatching" in said, ("hatching", said))
    style, said = style_of("Polygon", filled(QgsGradientFillSymbolLayer(QColor("#ff0000"), QColor("#0000ff"))))
    check(style["paint"]["fill-color"] == "#ff0000" and style["outline"]["width"] == 0, ("gradient", style))
    style, said = style_of("Polygon", filled(QgsSimpleLineSymbolLayer(QColor("#d62828"), 0.5)))
    check(style["paint"]["fill-opacity"] == 0.0 and style["outline"] == {"enabled": True, "width": 1.89, "color": "#d62828"}, ("line as outline", style))

    style, said = style_of("LineString", line({"color": "#264653", "width": "1"}))
    check("dash" not in said, ("solid line", said))
    style, said = style_of("LineString", line({"color": "#264653", "width": "1", "line_style": "dash"}))
    check("dash" in said, ("dashed line", said))
    road = line({"color": "#000000", "width": "2.4"})
    road.appendSymbolLayer(QgsSimpleLineSymbolLayer(QColor("#ffd000"), 1.4))
    style, said = style_of("LineString", road)
    check(style["paint"]["line-color"] == "#ffd000" and "2 symbol layers" in said, ("cased road", style, said))


def test_a_file_leaves_as_it_is_only_when_the_layer_shows_all_of_it(workdir):
    # A filtered or edited FlatGeobuf used to leave whole: features hidden by
    # the filter reached ALIGN.
    path = os.path.join(workdir, "towns.fgb")
    source = QgsVectorLayer("Point?crs=EPSG:4326&field=pop:integer", "towns", "memory")
    features = []
    for index in range(10):
        feature = QgsFeature(source.fields())
        feature.setAttributes([index])
        feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(index, 45)))
        features.append(feature)
    source.dataProvider().addFeatures(features)
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "FlatGeobuf"
    QgsVectorFileWriter.writeAsVectorFormatV3(source, path, QgsProject.instance().transformContext(), options)

    def sent(layer):
        result = exporter.export_layer(layer)
        return result.reused_source, QgsVectorLayer(result.path, "sent", "ogr").featureCount()

    def towns():
        layer = QgsVectorLayer(path, "towns", "ogr")
        check(layer.isValid(), "the FlatGeobuf opens in QGIS")
        return layer

    check(sent(towns()) == (True, 10), "the plain layer leaves as its file")

    layer = towns()
    check(layer.setSubsetString('"pop" < 3'), "QGIS takes the filter")
    check(sent(layer) == (False, 3), ("filter", sent(layer)))

    layer = towns()
    layer.addExpressionField('"pop" * 2', QgsField("double", QVariant.Int))
    check(sent(layer) == (False, 10), ("calculated field", sent(layer)))

    layer = towns()
    if layer.startEditing():
        layer.deleteFeature(next(layer.getFeatures()).id())
        check(sent(layer) == (False, 9), ("unsaved edit", sent(layer)))
        layer.rollBack()

    # Points and areas in one file: QGIS opens one layer per geometry type.
    from osgeo import ogr, osr

    mixed = os.path.join(workdir, "mixed.fgb")
    system = osr.SpatialReference()
    system.ImportFromEPSG(4326)
    file = ogr.GetDriverByName("FlatGeobuf").CreateDataSource(mixed)
    table = file.CreateLayer("mixed", system, ogr.wkbUnknown)
    for wkt in ("POINT (1 45)", "POINT (2 45)", "POLYGON ((1 45, 2 45, 2 46, 1 45))"):
        row = ogr.Feature(table.GetLayerDefn())
        row.SetGeometry(ogr.CreateGeometryFromWkt(wkt))
        table.CreateFeature(row)
    row = table = file = None
    layer = QgsVectorLayer(mixed + "|layername=mixed|geometrytype=Point", "points", "ogr")
    check(layer.isValid() and layer.featureCount() == 2, ("the points alone", layer.featureCount()))
    check(sent(layer) == (False, 2), ("one geometry type", sent(layer)))


def test_a_publish_no_longer_needs_the_layer_once_started(workdir):
    # The interface thread draws the layer while the task writes it. Reading
    # the layer or the project from both closed QGIS (2026-12-28): the task
    # writes from what was read at the click, whatever happens to the layer.
    layer = QgsVectorLayer("MultiPolygon?crs=EPSG:2154&field=name:string", "parcels", "memory")
    layer.dataProvider().addAttributes([QgsField("tags", QVariant.Map)] if hasattr(QVariant, "Map") else [])
    layer.updateFields()
    for index in range(3):
        feature = QgsFeature(layer.fields())
        feature.setAttributes([str(index), {"k": index}][: len(layer.fields())])
        feature.setGeometry(QgsGeometry.fromWkt("MULTIPOLYGON(((650000 6860000,650100 6860000,650100 6860100,650000 6860000)))"))
        layer.dataProvider().addFeatures([feature])
    # Neither has coordinates to convert: they leave as they are.
    for wkt in ("MULTIPOLYGON EMPTY", None):
        feature = QgsFeature(layer.fields())
        feature.setAttributes([wkt or "none", {}][: len(layer.fields())])
        if wkt:
            feature.setGeometry(QgsGeometry.fromWkt(wkt))
        layer.dataProvider().addFeatures([feature])
    write = exporter.prepare_for_publish(layer)
    layer.dataProvider().truncate()
    del layer
    gc.collect()

    outcome = []
    thread = threading.Thread(target=lambda: outcome.append(write()))
    thread.start()
    thread.join()
    written = QgsVectorLayer(outcome[0].path, "sent", "ogr")
    rows = sorted(written.getFeatures(), key=lambda row: row["name"])
    check([row["name"] for row in rows] == ["0", "1", "2", "MULTIPOLYGON EMPTY", "none"], (outcome[0].filename, [(row["name"], row.geometry().asWkt(0)[:30]) for row in rows]))
    check(written.crs().authid() == "EPSG:4326" and outcome[0].reprojected, "in WGS 84")
    check(abs(rows[0].geometry().boundingBox().xMinimum() - 2.317) < 0.01, rows[0].geometry().asWkt(3))
    if outcome[0].flattened:
        check(rows[1]["tags"] in ('{"k": 1}', {"k": 1}), rows[1]["tags"])

    # A point the target system cannot hold stops the publish, and is named.
    lost = QgsVectorLayer("Point?crs=EPSG:32631", "lost", "memory")
    feature = QgsFeature(lost.fields())
    feature.setGeometry(QgsGeometry.fromWkt("POINT(1e12 1e12)"))
    lost.dataProvider().addFeatures([feature])
    try:
        exporter.export_layer(lost)
    except exporter.ExportFailed as refused:
        check("feature 1 cannot be converted" in str(refused), str(refused))
    else:
        raise AssertionError("a feature was lost in silence")


def test_an_unexpected_error_is_said_by_the_task(workdir):
    class Task(object):
        error_message = None

        @guard.guarded
        def run(self):
            raise OSError(errno.ENOSPC, "No space left on device", "/a/path")

    task = Task()
    check(task.run() is False, "the task fails, QGIS goes on")
    check("No space left on device" in task.error_message and "/a/path" not in task.error_message, task.error_message)


def main():
    app = QgsApplication([], False)
    app.initQgis()
    workdir = tempfile.mkdtemp(prefix="align-smoke-style-")
    try:
        for test in (test_a_red_svg_marker_arrives_red, test_a_jpeg_and_its_world_file_keep_the_system_set_in_qgis,
                     test_real_symbols_read_the_same_on_qt5_and_qt6,
                     test_a_file_leaves_as_it_is_only_when_the_layer_shows_all_of_it,
                     test_a_publish_no_longer_needs_the_layer_once_started,
                     test_an_unexpected_error_is_said_by_the_task):
            test(workdir)
            print("ok  {}".format(test.__name__))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
        gc.collect()
        app.exitQgis()
    print("6 checks passed")


if __name__ == "__main__":
    main()
