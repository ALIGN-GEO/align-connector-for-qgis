# -*- coding: utf-8 -*-
"""An unexpected error in a task thread is said, it never closes QGIS.

An exception that leaves ``QgsTask.run`` reaches Qt in C++, where the best case
is a Python window about the plugin's code and the worst is the end of the
process. A full disk is enough to raise one.

Copyright (C) 2026 Geo Nova
SPDX-License-Identifier: GPL-2.0-or-later
"""
import functools
import traceback

from qgis.core import QgsMessageLog

from ..i18n import tr


def guarded(run):
    """``run``, whose unexpected errors become the task's own refusal.

    The log says where it happened, never the values at hand: an error's text
    may quote an address the store signed.
    """

    @functools.wraps(run)
    def safely(self):
        try:
            return run(self)
        except Exception as exc:  # noqa: BLE001 — nothing may escape into C++
            QgsMessageLog.logMessage("{}\n{}".format(type(exc).__name__, "".join(traceback.format_tb(exc.__traceback__))), "ALIGN")
            self.error_message = tr("The plugin met an unexpected problem ({}).").format(
                (exc.strerror if isinstance(exc, OSError) else None) or type(exc).__name__
            )
            return False

    return safely
