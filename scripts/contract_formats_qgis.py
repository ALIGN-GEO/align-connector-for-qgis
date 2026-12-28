#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Contract tests, inside QGIS: what each supported format becomes.

    python scripts/contract_formats_qgis.py     (with QGIS' Python)

A file of each format is written by GDAL, opened in QGIS, prepared by the
plugin as for a publish, and the file ALIGN would receive is read back and
compared with the data it started from. No account and no network.

Each test names the promise of CONTRAT.md it proves (@QG-n).

Copyright (C) 2026 Geo Nova
SPDX-License-Identifier: GPL-2.0-or-later
"""
import hashlib
import os
import pathlib
import shutil
import sys
import tempfile
import traceback

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import town  # noqa: E402
from osgeo import gdal, ogr  # noqa: E402
from qgis.core import (  # noqa: E402
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsGeometry,
    QgsProject,
    QgsRasterLayer,
    QgsVectorLayer,
    QgsVectorTileLayer,
)

ONE_TENTH_OF_A_METRE = 1e-6  # in degrees


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def digest(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def publish_file(layer):
    from align_connector.publish.exporter import export_for_publish

    check(layer.isValid(), "QGIS cannot open it")
    layer.setName("Bâtiments")
    return export_for_publish(layer)


def read_back(path):
    """Name -> (area, longitude, latitude), read by GDAL from the sent file."""
    source = ogr.Open(path)
    layer = source.GetLayer(0)
    system = layer.GetSpatialRef()
    check(system is not None and system.GetAuthorityCode(None) == "4326", "not in WGS 84")
    found = {}
    for feature in layer:
        centre = feature.GetGeometryRef().Centroid()
        fields = {feature.GetFieldDefnRef(i).GetName().lower(): feature.GetField(i) for i in range(feature.GetFieldCount())}
        found[fields.get("nom") or fields.get("name")] = (fields.get("surface"), centre.GetX(), centre.GetY())
    return found


def check_same_town(path, names=None):
    expected, areas = town.expected_centres(), town.features()
    names = set(names or expected)
    found = read_back(path)
    check(set(found) == names, "features: {} instead of {}".format(sorted(found, key=str), sorted(names)))
    for name in names:
        area, x, y = found[name]
        check(area is not None and int(area) == areas[name][1], "{}: surface {} instead of {}".format(name, area, areas[name][1]))
        away = max(abs(x - expected[name][0]), abs(y - expected[name][1]))
        check(away < ONE_TENTH_OF_A_METRE, "{} moved by {} degrees".format(name, away))


# -- vector formats -------------------------------------------------------------
def _ogr(extension, driver, epsg=town.LAMBERT93, options=(), layer_options=()):
    def build(folder):
        path = os.path.join(folder, "town" + extension)
        town.write_vector(path, driver, epsg, options, layer_options)
        return QgsVectorLayer(path, "x", "ogr")

    return build


def _csv(folder):
    path = os.path.join(folder, "town.csv")
    lines = ["nom;surface;x;y"]
    for name, (wkt, area) in town.features().items():
        centre = ogr.CreateGeometryFromWkt(wkt).Centroid()
        lines.append("{};{};{!r};{!r}".format(name, area, centre.GetX(), centre.GetY()))
    pathlib.Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return QgsVectorLayer("{}?type=csv&delimiter=;&xField=x&yField=y&crs=EPSG:2154".format(pathlib.Path(path).as_uri()), "x", "delimitedtext")


def _memory(_folder):
    layer = QgsVectorLayer("Polygon?crs=EPSG:2154&field=nom:string&field=surface:integer", "x", "memory")
    for name, (wkt, area) in town.features().items():
        feature = QgsFeature(layer.fields())
        feature.setGeometry(QgsGeometry.fromWkt(wkt))
        feature.setAttributes([name, area])
        layer.dataProvider().addFeature(feature)
    layer.updateExtents()
    return layer


def _virtual(folder):
    source = _ogr(".gpkg", "GPKG")(folder)
    source.setName("town_source")
    QgsProject.instance().addMapLayer(source)
    return QgsVectorLayer("?query=select * from town_source", "x", "virtual")


VECTORS = {
    "GeoPackage": _ogr(".gpkg", "GPKG"),
    "GeoPackage in Belgian Lambert 72": _ogr(".gpkg", "GPKG", 31370),
    "GeoPackage in Web Mercator": _ogr(".gpkg", "GPKG", 3857),
    "Shapefile": _ogr(".shp", "ESRI Shapefile", layer_options=("ENCODING=UTF-8",)),
    "Shapefile in Latin 1 (accents)": _ogr(".shp", "ESRI Shapefile", layer_options=("ENCODING=ISO-8859-1",)),
    "GeoJSON": _ogr(".geojson", "GeoJSON", town.WGS84),
    "FlatGeobuf": _ogr(".fgb", "FlatGeobuf"),
    "GML": _ogr(".gml", "GML"),
    "KML": _ogr(".kml", "LIBKML", town.WGS84),
    "KMZ": _ogr(".kmz", "LIBKML", town.WGS84),
    "MapInfo TAB": _ogr(".tab", "MapInfo File"),
    "File Geodatabase": _ogr(".gdb", "OpenFileGDB"),
    "SpatiaLite": _ogr(".sqlite", "SQLite", options=("SPATIALITE=YES",)),
    "CSV with X and Y": _csv,
    "temporary layer": _memory,
    "virtual layer": _virtual,
}


def _can_write(name):
    """A GDAL that cannot write a format cannot make the test's file: said, never silent."""
    driver = {"File Geodatabase": "OpenFileGDB"}.get(name)
    if driver is None:
        return True
    found = gdal.GetDriverByName(driver)
    return bool(found and found.GetMetadataItem("DCAP_CREATE"))


def test_every_vector_format_arrives_whole_and_in_place(folder):
    """@QG-2 every feature, its attributes, its place, whatever the format."""
    failures = []
    for i, (name, build) in enumerate(VECTORS.items()):
        if not _can_write(name):
            print("     not tried here: {} (this GDAL cannot write it)".format(name))
            continue
        workdir = os.path.join(folder, str(i))
        os.makedirs(workdir)
        result = None
        try:
            result = publish_file(build(workdir))
            check_same_town(result.path)
            print("     ok  " + name)
        except Exception as exc:
            failures.append("{}: {}".format(name, exc))
        finally:
            if result is not None and result.workdir:
                shutil.rmtree(result.workdir, ignore_errors=True)
    check(not failures, "\n       ".join(failures))


def test_a_gpx_file_arrives_whole(folder):
    """@QG-2 waypoints, with their names."""
    path = os.path.join(folder, "walk.gpx")
    pathlib.Path(path).write_text(
        '<?xml version="1.0"?><gpx version="1.1" creator="t" xmlns="http://www.topografix.com/GPX/1/1">'
        '<wpt lat="48.86" lon="2.35"><name>Église</name></wpt><wpt lat="48.87" lon="2.36"><name>Gare</name></wpt></gpx>',
        encoding="utf-8",
    )
    found = read_back(publish_file(QgsVectorLayer(path + "|layername=waypoints", "x", "ogr")).path)
    check(set(found) == {"Église", "Gare"}, found)
    check(abs(found["Église"][1] - 2.35) < 1e-9 and abs(found["Église"][2] - 48.86) < 1e-9, found)


# -- rasters --------------------------------------------------------------------
def _image(driver, extension, bands=3, float_values=False, options=(), uri="{}"):
    def build(folder):
        path = os.path.join(folder, "relief." + extension)
        town.write_raster(path, driver, bands, float_values, options)
        return QgsRasterLayer(uri.format(path), "x", "gdal")

    return build


def _with_world_file(driver, extension):
    def build(folder):
        layer = _image(driver, extension, options=("WORLDFILE=YES",))(folder)
        layer.setCrs(QgsCoordinateReferenceSystem("EPSG:2154"))
        return layer

    return build


def _translated(output, extension):
    def build(folder):
        source = town.write_raster(os.path.join(folder, "source.tif"))
        path = os.path.join(folder, "relief." + extension)
        gdal.Translate(path, source, format=output)
        return QgsRasterLayer(path, "x", "gdal")

    return build


RASTERS = {
    "GeoTIFF": _image("GTiff", "tif"),
    "GeoTIFF with decimal values": _image("GTiff", "tif", 1, True),
    "JPEG with its world file": _with_world_file("JPEG", "jpg"),
    "PNG with its world file": _with_world_file("PNG", "png"),
    "JPEG 2000": _image("JP2OpenJPEG", "jp2", options=("QUALITY=100", "REVERSIBLE=YES")),
    "ASCII grid": _image("AAIGrid", "asc", 1),
    "Erdas IMG": _image("HFA", "img"),
    "NetCDF": _image("netCDF", "nc", 1, True, uri='NETCDF:"{}":Band1'),
    "VRT": _translated("VRT", "vrt"),
    "GeoPackage raster": _translated("GPKG", "gpkg"),
}


def test_every_raster_format_arrives_with_its_values_and_place(folder):
    """@QG-3 the same pixels, bands and place, whatever the format."""
    failures = []
    for i, (name, build) in enumerate(RASTERS.items()):
        workdir = os.path.join(folder, str(i))
        os.makedirs(workdir)
        result = None
        try:
            layer = build(workdir)
            result = publish_file(layer)
            source = gdal.Open(layer.source())
            sent = gdal.Open(result.path)
            check(sent.GetDriver().ShortName == "GTiff", "sent as " + sent.GetDriver().ShortName)
            check((sent.RasterXSize, sent.RasterYSize) == (source.RasterXSize, source.RasterYSize), "size changed")
            system = sent.GetSpatialRef()
            check(system is not None and system.IsSame(town.srs(town.LAMBERT93)), "its system was lost")
            place = sent.GetGeoTransform()
            check(abs(place[0] - town.X0) < 0.01 and abs(place[3] - (town.Y0 + 1280)) < 0.01 and abs(place[1] - 20) < 1e-6, "moved: {}".format(place))
            check(sent.RasterCount >= min(source.RasterCount, 3), "{} bands instead of {}".format(sent.RasterCount, source.RasterCount))
            for band in range(1, min(source.RasterCount, 3) + 1):
                same = (sent.GetRasterBand(band).ReadAsArray() == source.GetRasterBand(band).ReadAsArray()).all()
                check(same, "band {} has other values".format(band))
            print("     ok  " + name)
        except Exception as exc:
            failures.append("{}: {}".format(name, exc))
        finally:
            if result is not None and result.workdir:
                shutil.rmtree(result.workdir, ignore_errors=True)
    check(not failures, "\n       ".join(failures))


# -- files that leave as they are -----------------------------------------------
def _mbtiles(folder):
    source = town.write_vector(os.path.join(folder, "town.gpkg"), "GPKG", town.WGS84)
    path = os.path.join(folder, "town.mbtiles")
    gdal.VectorTranslate(path, source, format="MBTiles", datasetCreationOptions=["MINZOOM=12", "MAXZOOM=14"])
    return QgsVectorTileLayer("type=mbtiles&url=" + path, "x"), path


def test_a_file_already_fit_for_the_web_leaves_byte_for_byte(folder):
    """@QG-4 FlatGeobuf and GeoParquet in WGS 84, GeoTIFF, vector MBTiles."""
    ready = {}
    flatgeobuf = town.write_vector(os.path.join(folder, "town.fgb"), "FlatGeobuf", town.WGS84)
    ready["FlatGeobuf"] = (QgsVectorLayer(flatgeobuf, "x", "ogr"), flatgeobuf)
    if ogr.GetDriverByName("Parquet") is not None:
        parquet = town.write_vector(os.path.join(folder, "town.parquet"), "Parquet", town.WGS84)
        ready["GeoParquet"] = (QgsVectorLayer(parquet, "x", "ogr"), parquet)
    else:
        print("     not tried here: GeoParquet (this GDAL has no Parquet driver)")
    tiff = town.write_raster(os.path.join(folder, "relief.tif"))
    ready["GeoTIFF"] = (QgsRasterLayer(tiff, "x", "gdal"), tiff)
    ready["vector MBTiles"] = _mbtiles(folder)
    for name, (layer, path) in ready.items():
        before = digest(path)
        result = publish_file(layer)
        check(result.workdir is None, "{}: nothing to clean, the file is the user's".format(name))
        check(digest(result.path) == before, name + ": the bytes changed")
        print("     ok  " + name)


# -- what leaves, and what stays ------------------------------------------------
def test_a_filter_and_a_selection_are_respected(folder):
    """@QG-8 only what the filter keeps, or what is selected, is sent."""
    from align_connector.publish.exporter import export_for_publish

    for extension, driver, epsg in ((".gpkg", "GPKG", town.LAMBERT93), (".fgb", "FlatGeobuf", town.WGS84)):
        path = town.write_vector(os.path.join(folder, "town" + extension), driver, epsg)
        kept = [name for name, (_wkt, area) in town.features().items() if area > 5000]
        filtered = QgsVectorLayer(path, "x", "ogr")
        filtered.setSubsetString('"surface" > 5000')
        check(0 < len(kept) < 12, kept)
        check_same_town(publish_file(filtered).path, kept)
        selected = QgsVectorLayer(path, "x", "ogr")
        selected.selectByExpression("\"nom\" = 'Bâtiment 3'")
        check_same_town(export_for_publish(selected, selected_only=True).path, ["Bâtiment 3"])


def test_a_change_not_saved_yet_is_part_of_what_is_sent(folder):
    """@QG-8 what QGIS shows is what leaves."""
    path = town.write_vector(os.path.join(folder, "town.gpkg"), "GPKG")
    layer = QgsVectorLayer(path, "x", "ogr")
    check(layer.startEditing(), "it can be edited")
    gone = next(f for f in layer.getFeatures() if f["nom"] == "Bâtiment 1")
    layer.deleteFeature(gone.id())
    check_same_town(publish_file(layer).path, [name for name in town.features() if name != "Bâtiment 1"])
    check(layer.isEditable() and layer.isModified(), "the change is still unsaved in QGIS")
    layer.rollBack()


def test_a_layer_without_a_system_is_refused(_folder):
    """@QG-6 it could only land in the wrong place."""
    from align_connector.publish.exporter import ExportFailed

    layer = _memory(None)
    layer.setCrs(QgsCoordinateReferenceSystem())
    try:
        publish_file(layer)
    except ExportFailed as exc:
        check("coordinate" in str(exc).lower(), exc)
        return
    check(False, "it was sent")


#: As users name their folders. Windows keeps a file open: its clean-up may fail.
FOLDER = "donn\u00e9es d'\u00e9t\u00e9 "


def main():
    app = QgsApplication([], False)
    app.initQgis()
    failed = 0
    for name, test in [(n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)]:
        print("--", name)
        with tempfile.TemporaryDirectory(prefix=FOLDER, ignore_cleanup_errors=True) as folder:
            try:
                test(folder)
                print("ok  ", name)
            except Exception:
                failed += 1
                print("FAIL", name)
                traceback.print_exc(file=sys.stdout)
            QgsProject.instance().clear()
    print("\n{} failure(s)".format(failed))
    sys.stdout.flush()
    os._exit(1 if failed else 0)


if __name__ == "__main__":
    main()
