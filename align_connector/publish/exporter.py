# -*- coding: utf-8 -*-
"""Turning a QGIS layer into a file ALIGN accepts.

A QGIS layer is not a file: it may be a database table, a WFS response, a
selection, or a file in a format ALIGN does not take. Publishing therefore
starts by writing one — and *which* format is written matters more than it
looks:

* **FlatGeobuf** is the default. It is binary, compact, keeps field types, and
  streams — all of which count when the result is about to be pushed over a
  slow uplink for an hour.
* **GeoJSON** is the fallback, for the rare build where the FlatGeobuf driver
  is missing. It is universal, but larger and lossier on types.

**Every vector file leaves in WGS 84 (EPSG:4326).** ALIGN stores a vector as it
arrives and its viewer reads longitude/latitude: a file in metres (Lambert 72,
RD New) would land outside the world, silently. Reprojecting here is lossless
for a vector and uses the project's own transformation context, datum shifts
and grids included; it is announced before the send, and the original system
travels in the provenance (TCK-2199). A raster goes the other way — reprojected
on the server, original kept — because a reprojected raster is not lossless.
**A layer published as a feature service keeps its own system** (TCK-2320):
ALIGN stores a service in the projection of the data (Lambert 93 stays Lambert
93), so the file leaves untouched in it when the system has an EPSG code.

**Complex fields are flattened to JSON text before writing.** Open-data layers
routinely carry map or list attributes — an OpenDataSoft export gives every
feature a `geo_point_2d` map — and no GIS file format accepts them. Writing
would fail per feature with "invalid type for field", which reads to the user
as "this plugin cannot publish my layer". Serialising to text keeps the value
and lets the publish through; dropping the field would be quieter and worse.

Copyright (C) 2026 Geo Nova
SPDX-License-Identifier: GPL-2.0-or-later
"""
import contextlib
import os
import re
import shutil
import tempfile

from qgis.core import QgsRasterLayer, QgsVectorFileWriter, QgsVectorLayer, QgsVectorTileLayer

from ..i18n import tr
from .vector_writer import VectorSnapshot, WriteFailed, write_snapshot

#: Formats we can write, best first. `(driver, extension, content type)`.
_FORMATS = (
    ("FlatGeobuf", "fgb", "application/x-flatgeobuf"),
    ("GeoJSON", "geojson", "application/geo+json"),
)

#: Cloud-native vector files the viewer reads as they are (TCK-2206, rule 22:
#: an upload keeps its format). Sent untouched when nothing has to change on
#: the way: `extension → (extension sent, content type)`.
_PASSTHROUGH_VECTOR = {
    ".fgb": ("fgb", "application/x-flatgeobuf"),
    ".parquet": ("parquet", "application/vnd.apache.parquet"),
    ".geoparquet": ("parquet", "application/vnd.apache.parquet"),
}


class ExportFailed(Exception):
    """The layer could not be written, with a reason fit to show a human."""


class ExportResult(object):
    """What the publish will send — and what may be deleted afterwards.

    ``workdir`` is the directory *this module created*, or ``None`` when the
    file belongs to the user. That distinction is the whole point of the class:
    a raster already stored as a GeoTIFF is sent untouched, and the cleanup step
    must never be able to reach into the user's own folder.
    """

    def __init__(
        self, path, filename, content_type, workdir=None, flattened=(), reused_source=False,
        already_servable=False, source_crs=None, reprojected=False,
    ):
        self.path = path
        self.filename = filename
        self.content_type = content_type
        self.workdir = workdir
        #: Attributes serialised to JSON text to make the layer writable.
        self.flattened = list(flattened)
        #: True when ``path`` is the user's own file, not a copy we produced.
        self.reused_source = reused_source
        #: True when this file is VERIFIED to need no server-side conversion.
        #: Declared to ALIGN so the conversion ceiling does not apply to it.
        self.already_servable = already_servable
        #: The layer's own coordinate system (``"EPSG:31370"``), recorded in the
        #: provenance so the origin is never lost; ``None`` when unknown.
        self.source_crs = source_crs
        #: True when the file was written in WGS 84 from another system.
        self.reprojected = reprojected


def safe_basename(name, extension):
    """A filename ALIGN will accept, derived from the layer's name.

    The server rejects path separators and traversal segments outright, so the
    slug is built from what is left rather than trusting a layer name typed by
    someone else.
    """
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", (name or "layer").strip()).strip("-._")
    stem = stem[:80] or "layer"
    return "{}.{}".format(stem, extension)


def available_formats():
    """The formats this QGIS build can actually write, best first."""
    drivers = {driver.driverName for driver in QgsVectorFileWriter.ovrDriverList()} if hasattr(
        QgsVectorFileWriter, "ovrDriverList"
    ) else None
    if drivers is None:
        return _FORMATS
    return tuple(fmt for fmt in _FORMATS if fmt[0] in drivers) or _FORMATS


# ---------------------------------------------------------------------------
# Coordinates: every vector leaves in WGS 84 (TCK-2199)
# ---------------------------------------------------------------------------

#: The system every vector file is written in. Not a choice offered to the
#: user: the viewer reads nothing else, and the display projection (Web
#: Mercator, or the globe) is the viewer's business, not the file's.
TARGET_AUTHID = "EPSG:4326"

#: Identifiers that already mean longitude/latitude on WGS 84.
_WGS84_AUTHIDS = ("EPSG:4326", "OGC:CRS84")

KEEP = "keep"
TRANSFORM = "transform"
REFUSE = "refuse"


def crs_plan(authid, valid=True):
    """Decide what to do with a layer's coordinates before writing it.

    Pure, so the decision is proven without QGIS. ``valid`` is what
    ``QgsCoordinateReferenceSystem.isValid()`` says; ``authid`` is the authority
    identifier (``"EPSG:31370"``), empty when the system has none.

    :returns: ``KEEP`` (already WGS 84), ``TRANSFORM``, or ``REFUSE`` — a layer
        without a usable system cannot be placed by anyone, and sending it
        would only move the silence to the map.
    """
    if not valid:
        return REFUSE
    normalised = (authid or "").strip().upper()
    if not normalised:
        # A valid custom system without an authority id still transforms:
        # QGIS knows it, even though nobody registered it.
        return TRANSFORM
    return KEEP if normalised in _WGS84_AUTHIDS else TRANSFORM


def service_crs_plan(authid, valid=True):
    """``crs_plan`` for a layer published as a feature service. Pure.

    ALIGN stores a service in the data's own projection when it can name it:
    a system with an EPSG code is kept as it is; one without (a custom
    definition) is converted to WGS 84 as for any publish.
    """
    plan = crs_plan(authid, valid)
    if plan == TRANSFORM and (authid or "").strip().upper().startswith("EPSG:"):
        return KEEP
    return plan


def reprojection_notice(authid, valid=True):
    """The sentence a publisher reads before sending, or ``None`` when there is nothing to say."""
    plan = crs_plan(authid, valid)
    if plan == REFUSE:
        return tr(
            "This layer has no coordinate reference system. Set one (Layer Properties, "
            "Source) before publishing."
        )
    if plan == TRANSFORM:
        origin = (authid or "").strip() or tr("its custom coordinate system")
        return tr(
            "Coordinates will be converted from {} to WGS 84 (EPSG:4326) on export; "
            "the layer itself is not changed."
        ).format(origin)
    return None


def vector_passthrough(source, provider, authid, valid=True, selected_only=False, altered=False):
    """The layer's own file, when it can leave as it is. Pure.

    Four conditions, each one a reason to rewrite otherwise: an OGR file in a
    format the viewer reads untouched; already in WGS 84 (the viewer's FGB
    door never reprojects, TCK-2199); the whole layer (a selection is a
    subset, not the file); and a layer that says what its file says
    (``altered``): a filter, edits not saved yet, joined or calculated fields
    make the file more, or less, than what the publisher sees.

    :returns: ``(path, extension, content_type)`` or ``None``
    """
    if selected_only or altered or (provider or "").lower() != "ogr":
        return None
    candidate, _, options = (source or "").partition("|")
    candidate = candidate.strip()
    # Only the layer's name may follow the file: any other option (a filter,
    # one geometry type of a mixed file) shows a part of it.
    if any(not option.strip().lower().startswith("layername=") for option in options.split("|") if option.strip()):
        return None
    entry = _PASSTHROUGH_VECTOR.get(os.path.splitext(candidate)[1].lower())
    if entry is None or crs_plan(authid, valid) != KEEP:
        return None
    return candidate, entry[0], entry[1]


def differs_from_file(layer):
    """Whether the layer shows something else than its file: a filter, edits
    not saved, or fields the file does not hold (joined, calculated). The
    publisher sends the layer's own features; one a filter leaves out must
    not leave with the file."""
    if (layer.subsetString() or "").strip() or layer.isModified():
        return True
    provider = layer.dataProvider()
    return provider is not None and layer.fields().names() != provider.fields().names()


def passthrough_source_of(layer, selected_only=False):
    """`vector_passthrough` for a real layer, with the file checked on disk."""
    crs = layer.crs()
    provider = layer.dataProvider()
    ready = vector_passthrough(
        layer.source(), provider.name() if provider is not None else "", crs.authid(), crs.isValid(), selected_only,
        altered=differs_from_file(layer),
    )
    if ready is None or not os.path.isfile(ready[0]):
        return None
    return ready


def prepare_layer(layer, selected_only=False, keep_crs=False):
    """Read what the export of ``layer`` needs, on the interface thread.

    :param selected_only: write only the selected features
    :param keep_crs: a feature-service publish: keep the layer's system when it
        has an EPSG code (:func:`service_crs_plan`)
    :returns: a function to call in any thread, which writes the file (in
        WGS 84) and answers an :class:`ExportResult`
    :raises ExportFailed: when there is nothing to write, or when the layer has
        no coordinate reference system
    """
    if layer is None:
        raise ExportFailed(tr("No layer selected."))
    if not layer.isValid():
        raise ExportFailed(tr("That layer is not valid: QGIS cannot read it."))

    crs = layer.crs()
    plan = (service_crs_plan if keep_crs else crs_plan)(crs.authid(), crs.isValid())
    if plan == REFUSE:
        raise ExportFailed(reprojection_notice(crs.authid(), crs.isValid()))

    snapshot = VectorSnapshot(layer, selected_only)
    if snapshot.count == 0:
        raise ExportFailed(
            tr("There is nothing to publish: the selection is empty.")
            if selected_only
            else tr("That layer has no features.")
        )

    # A file the viewer reads as it is leaves as it is (TCK-2206): nothing is
    # rewritten, nothing is reprojected, nothing is deleted afterwards.
    ready = passthrough_source_of(layer, selected_only)
    if ready is not None:
        path, extension, content_type = ready
        result = ExportResult(
            path=path,
            filename=safe_basename(snapshot.name, extension),
            content_type=content_type,
            workdir=None,
            reused_source=True,
            source_crs=crs.authid() or None,
        )
        return lambda: result
    return lambda: _write_vector(snapshot, plan)


def export_layer(layer, selected_only=False, keep_crs=False):
    """:func:`prepare_layer` and its writing, in one go."""
    return prepare_layer(layer, selected_only, keep_crs)()


def _write_vector(snapshot, plan):
    """The file, in the best format this QGIS writes. Runs in the task thread."""
    with writing_folder() as directory:
        return _write_first_accepted(snapshot, plan, directory)


@contextlib.contextmanager
def writing_folder():
    """A folder of our own for the file. A write that fails leaves nothing
    of the user's data behind; one that succeeds hands the folder over."""
    directory = tempfile.mkdtemp(prefix="align-publish-")
    try:
        yield directory
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise


def _write_first_accepted(snapshot, plan, directory):
    last_error = None
    for driver, extension, content_type in available_formats():
        filename = safe_basename(snapshot.name, extension)
        path = os.path.join(directory, filename)
        try:
            write_snapshot(snapshot, path, driver, TARGET_AUTHID if plan == TRANSFORM else None)
        except WriteFailed as exc:
            last_error = str(exc) or tr("the writer refused the layer")
            continue
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            last_error = tr("the writer produced an empty file")
            continue
        return ExportResult(
            path=path,
            filename=filename,
            content_type=content_type,
            workdir=directory,
            flattened=snapshot.complex_fields(),
            source_crs=snapshot.crs.authid() or None,
            reprojected=plan == TRANSFORM,
        )
    raise ExportFailed(tr("Could not write this layer to a publishable file ({}).").format(last_error))


# ---------------------------------------------------------------------------
# The one place that answers "what can this plugin send?"
# ---------------------------------------------------------------------------

def publishable_kind(layer):
    """``'vector'``, ``'raster'``, ``'archive'`` (a vector tile archive on
    disk, TCK-2206), or ``None`` when this layer cannot be sent.

    The dialog and the export share this function on purpose. Offering a layer
    the export would then refuse — or hiding one it could have handled — is the
    kind of drift two separate lists produce within a release.
    """
    if layer is None:
        return None
    try:
        if not layer.isValid():
            return None
    except AttributeError:
        return None
    if isinstance(layer, QgsVectorLayer):
        return "vector"
    if isinstance(layer, QgsRasterLayer):
        return "raster"
    if isinstance(layer, QgsVectorTileLayer):
        return "archive"
    return None


def prepare_for_publish(layer, selected_only=False, as_service=False):
    """Read, on the interface thread, all that writing this layer will need.

    The layer and the project are never read from the task thread: see
    ``vector_writer``.

    :param as_service: the layer becomes a feature service (vector only):
        its own coordinate system is kept (:func:`service_crs_plan`)
    :returns: a function for the task thread, which answers an :class:`ExportResult`
    :raises ExportFailed: when the layer is of a kind the plugin does not send
    """
    kind = publishable_kind(layer)
    if as_service and kind != "vector":
        raise ExportFailed(tr("Only a vector layer can be published as a feature service."))
    if kind == "vector":
        return prepare_layer(layer, selected_only=selected_only, keep_crs=as_service)
    if kind == "raster":
        # Imported here, not at module load: the raster half imports this
        # module for its result type, so a top-level import would be a cycle.
        from .raster import prepare_raster

        return prepare_raster(layer)
    if kind == "archive":
        from .tiles import export_archive

        archive = export_archive(layer)
        return lambda: archive
    raise ExportFailed(
        tr("ALIGN can publish vector and raster layers. “{}” is neither.").format(
            layer.name() if layer is not None else tr("This layer")
        )
    )


def export_for_publish(layer, selected_only=False, as_service=False):
    """:func:`prepare_for_publish` and its writing, in one go."""
    return prepare_for_publish(layer, selected_only, as_service)()
