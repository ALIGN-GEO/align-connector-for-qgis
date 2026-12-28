# -*- coding: utf-8 -*-
"""Writing a vector layer without touching the layer from another thread.

A publish writes its file in a task thread, so that QGIS stays usable. The
layer and the project belong to the interface thread, which draws them at the
same time: QGIS' own writer reads both when it is given a layer, and the two
threads meeting there corrupted QGIS' memory and closed it. It took about one
run in sixty of the contract tests to see it (2026-12-28).

So the work is in two halves. :class:`VectorSnapshot` reads what the publish
needs, on the interface thread, when the user clicks. :func:`write_snapshot`
runs in the task thread and knows only the snapshot. The features come from
``QgsVectorLayerFeatureSource``, which QGIS made for exactly this: its map
drawing reads layers through it from other threads, filter, edits not saved
yet, joined and calculated fields included.

Copyright (C) 2026 Geo Nova
SPDX-License-Identifier: GPL-2.0-or-later
"""
import json

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsFeature,
    QgsFeatureRequest,
    QgsField,
    QgsFields,
    QgsProject,
    QgsVectorFileWriter,
    QgsVectorLayerFeatureSource,
    QgsWkbTypes,
)
from qgis.PyQt.QtCore import QVariant

from ..i18n import tr
from ..qtcompat import qt_enum

#: Attribute types no vector format can store, serialised to JSON text instead.
#: Qt's numeric type ids (QMetaType::QVariantMap, QVariantList, QStringList,
#: QVariantHash), stable across Qt5 and Qt6: QGIS 3 answers ``field.type()``
#: with a ``QVariant.Type`` (an int on PyQt5), QGIS 4 with a ``QMetaType.Type``
#: enum member, and the id is what both agree on (TCK-2180).
_COMPLEX_TYPE_IDS = frozenset((8, 9, 11, 28))


class WriteFailed(Exception):
    """The driver refused the file, a feature or a coordinate; says which."""


class VectorSnapshot(object):
    """What a publish needs of a vector layer. Built on the interface thread."""

    def __init__(self, layer, selected_only=False):
        self.name = layer.name()
        self.crs = QgsCoordinateReferenceSystem(layer.crs())
        self.fields = QgsFields(layer.fields())
        self.wkb_type = layer.wkbType()
        self.selected_ids = layer.selectedFeatureIds() if selected_only else None
        self.count = len(self.selected_ids) if selected_only else layer.featureCount()
        #: A Shapefile answers "polygon" even when it holds multipolygons.
        self.type_may_lie = "shapefile" in (layer.storageType() or "").lower()
        #: The project's: it carries the datum shifts and grids the user
        #: chose, which a bare context would silently drop.
        self.transform_context = QgsProject.instance().transformContext()
        self._source = QgsVectorLayerFeatureSource(layer)

    def features(self):
        request = QgsFeatureRequest()
        if self.selected_ids is not None:
            request.setFilterFids(self.selected_ids)
        return self._source.getFeatures(request)

    def complex_fields(self):
        return [field.name() for field in self.fields if _is_complex(field)]


def write_snapshot(snapshot, path, driver, target_authid=None):
    """Write the snapshot to ``path``. Runs in any thread.

    :param target_authid: convert the coordinates to this system; ``None``
        keeps the layer's own
    :raises WriteFailed: with the driver's reason
    """
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = driver
    options.fileEncoding = "UTF-8"

    target, transform = snapshot.crs, None
    if target_authid is not None:
        target = QgsCoordinateReferenceSystem(target_authid)
        transform = QgsCoordinateTransform(snapshot.crs, target, snapshot.transform_context)

    fields, as_text = _writable_fields(snapshot.fields)
    writer = QgsVectorFileWriter.create(path, fields, _wkb_type(snapshot), target, snapshot.transform_context, options)
    written = 0
    try:
        _check(writer)
        for feature in snapshot.features():
            if transform is not None and not feature.geometry().isEmpty():
                feature.setGeometry(_moved(feature.geometry(), transform, feature.id()))
            if not writer.addFeature(_with_text(feature, fields, as_text) if as_text else feature):
                raise WriteFailed(writer.errorMessage())
            written += 1
        # What is still in memory is written now, while a refusal can be read.
        writer.flushBuffer()
        _check(writer)
    finally:
        del writer  # closes the file
    kept = _features_in(path)
    if kept is not None and kept < written:
        # FlatGeobuf before GDAL 3.5 (QGIS 3.22) accepts a feature without
        # geometry and drops it. The next format keeps it.
        raise WriteFailed(tr("the file kept {} of {} features").format(kept, written))


def _features_in(path):
    """How many features the file really holds; ``None`` when nobody can say."""
    try:
        from osgeo import ogr
    except ImportError:  # pragma: no cover — a QGIS build without the bindings
        return None
    try:
        source = ogr.Open(path)
        return None if source is None else source.GetLayer(0).GetFeatureCount()
    except RuntimeError:  # GDAL told to raise, by QGIS or another plugin
        return None


def _check(writer):
    if writer.hasError() != qt_enum(QgsVectorFileWriter, "WriterError", "NoError"):
        raise WriteFailed(writer.errorMessage())


def _moved(geometry, transform, feature_id):
    """The geometry in the target system. A point that cannot be converted
    stops the publish: a feature left out in silence is a loss nobody sees."""
    try:
        done = geometry.transform(transform)
    except QgsCsException:
        done = None
    if done != 0:
        raise WriteFailed(tr("the coordinates of feature {} cannot be converted").format(feature_id))
    return geometry


def _wkb_type(snapshot):
    """The type to declare: the layer's, or its multi form when a Shapefile
    that says "polygon" holds multipolygons."""
    if not snapshot.type_may_lie or QgsWkbTypes.isMultiType(snapshot.wkb_type):
        return snapshot.wkb_type
    for feature in snapshot.features():
        if feature.hasGeometry() and QgsWkbTypes.isMultiType(feature.geometry().wkbType()):
            return QgsWkbTypes.multiType(snapshot.wkb_type)
    return snapshot.wkb_type


def _writable_fields(fields):
    """The fields to declare, and the positions of those written as JSON text."""
    declared, as_text = QgsFields(), []
    for index, field in enumerate(fields):
        if _is_complex(field):
            as_text.append(index)
            field = QgsField(field.name(), _string_type())
        declared.append(field)
    return declared, as_text


def _with_text(feature, fields, as_text):
    values = feature.attributes()
    for index in as_text:
        values[index] = _as_text(values[index])
    copy = QgsFeature(fields)
    copy.setGeometry(feature.geometry())
    copy.setAttributes(values)
    return copy


def _is_complex(field):
    kind = field.type()
    return getattr(kind, "value", kind) in _COMPLEX_TYPE_IDS


def _string_type():
    """The field type of a text column, for the QgsField constructor at hand.

    QGIS 3.38 introduced the ``QMetaType`` overload and QGIS 4 keeps only
    that one; older releases take ``QVariant.String``.
    """
    try:
        from qgis.PyQt.QtCore import QMetaType

        return QMetaType.Type.QString
    except (ImportError, AttributeError):
        return QVariant.String


def _as_text(value):
    """A JSON rendering of a complex value, stable enough to be read back."""
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)
