# -*- coding: utf-8 -*-
"""A small invented town, the data the contract tests publish.

Written with GDAL alone, never with the plugin: what comes out of the plugin
is compared with the values here, not with what the plugin read.

Copyright (C) 2026 Geo Nova
SPDX-License-Identifier: GPL-2.0-or-later
"""
from osgeo import gdal, ogr, osr

gdal.UseExceptions()
ogr.UseExceptions()

X0, Y0 = 652000.0, 6862000.0  # Lambert 93, Paris
LAMBERT93 = 2154
WGS84 = 4326


#: A folder named as users do: accents, a space, an apostrophe.
FOLDER = "donn\u00e9es d'\u00e9t\u00e9 "


def srs(epsg):
    system = osr.SpatialReference()
    system.ImportFromEPSG(epsg)
    system.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return system


def features():
    """Twelve buildings: name -> (rectangle in Lambert 93, area)."""
    town = {}
    for i in range(12):
        x, y = X0 + (i % 4) * 300, Y0 + (i // 4) * 400
        w, h = 50 + 7 * i, 40 + 5 * i
        ring = "{0} {1},{2} {1},{2} {3},{0} {3},{0} {1}".format(x, y, x + w, y + h)
        town["Bâtiment {}".format(i + 1)] = ("POLYGON(({}))".format(ring), w * h)
    return town


def expected_centres():
    """Name -> (longitude, latitude) of each building, by GDAL."""
    to_wgs84 = osr.CoordinateTransformation(srs(LAMBERT93), srs(WGS84))
    centres = {}
    for name, (wkt, _area) in features().items():
        geometry = ogr.CreateGeometryFromWkt(wkt)
        geometry.Transform(to_wgs84)
        centre = geometry.Centroid()
        centres[name] = (centre.GetX(), centre.GetY())
    return centres


def write_vector(path, driver, epsg=LAMBERT93, options=(), layer_options=()):
    # QGIS sets this option to "" once it has opened a layer, and GDAL then writes
    # a Shapefile's text without converting it to the encoding it declares.
    qgis_encoding = gdal.GetConfigOption("SHAPE_ENCODING")
    gdal.SetConfigOption("SHAPE_ENCODING", None)
    source = ogr.GetDriverByName(driver).CreateDataSource(path, options=list(options))
    layer = source.CreateLayer("batiments", srs(epsg), ogr.wkbPolygon, options=list(layer_options))
    layer.CreateField(ogr.FieldDefn("nom", ogr.OFTString))
    layer.CreateField(ogr.FieldDefn("surface", ogr.OFTInteger))
    transform = osr.CoordinateTransformation(srs(LAMBERT93), srs(epsg))
    for name, (wkt, area) in features().items():
        geometry = ogr.CreateGeometryFromWkt(wkt)
        if epsg != LAMBERT93:
            geometry.Transform(transform)
        feature = ogr.Feature(layer.GetLayerDefn())
        feature.SetGeometry(geometry)
        feature.SetField("nom", name)
        feature.SetField("surface", area)
        layer.CreateFeature(feature)
    layer = None
    source = None
    gdal.SetConfigOption("SHAPE_ENCODING", qgis_encoding)
    return path


def write_raster(path, driver="GTiff", bands=3, float_values=False, options=()):
    import numpy

    size, pixel = 64, 20.0
    kind = gdal.GDT_Float32 if float_values else gdal.GDT_Byte
    image = gdal.GetDriverByName("MEM").Create("", size, size, bands, kind)
    image.SetGeoTransform((X0, pixel, 0, Y0 + size * pixel, 0, -pixel))
    image.SetProjection(srs(LAMBERT93).ExportToWkt())
    rows, columns = numpy.mgrid[0:size, 0:size]
    for band in range(bands):
        image.GetRasterBand(band + 1).WriteArray((rows * 2 + columns + band * 20) % 250)
    copy = gdal.GetDriverByName(driver).CreateCopy(path, image, options=list(options))
    copy = None  # noqa: F841 - closes the file
    return path
