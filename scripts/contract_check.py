#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""The contract and its tests agree, and what the source alone can prove.

    python scripts/contract_check.py

Every promise of CONTRAT.md is numbered QG-n; the test that proves it carries
@QG-n. A promise without a test, or a test without a promise, fails here.

Contract (CONTRAT.md): @QG-14 @QG-18 @QG-20 @QG-23

Copyright (C) 2026 Geo Nova
SPDX-License-Identifier: GPL-2.0-or-later
"""
import ast
import configparser
import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
PLUGIN = REPO / "align_connector"
SOURCES = {path.relative_to(REPO).as_posix(): ast.parse(path.read_text(encoding="utf-8")) for path in sorted(PLUGIN.rglob("*.py"))}

#: What a QGIS install brings: Python's own modules, QGIS' and GDAL's bindings.
FROM_QGIS = {"qgis", "osgeo"}
#: Python 3.9 has no sys.stdlib_module_names: the ones the plugin uses.
STANDARD = {
    "base64", "binascii", "collections", "configparser", "contextlib", "datetime", "functools", "hashlib", "html", "http", "json", "math",
    "os", "platform", "re", "secrets", "shutil", "socket", "tempfile", "threading", "time", "traceback", "unicodedata", "urllib", "zipfile",
}
#: Text that is not shown to the user, or is in English on purpose (the
#: diagnostic is for the support; the others are QGIS expressions).
NOT_SAID = {"align_connector/diagnostic.py", "align_connector/form_rules.py"}
NAMES = {"ArcGIS Image Service", "ALIGN Connector", "ALIGN Connector {}", "Server response: "}  # the last one is QGIS' own prefix


def the_promises_and_the_tests_name_each_other():
    promised = re.findall(r"^\| (QG-\d+) \|", (REPO / "CONTRAT.md").read_text(encoding="utf-8"), re.M)
    proven = set()
    for script in sorted((REPO / "scripts").glob("*.py")):
        proven |= set(re.findall(r"@(QG-\d+)", script.read_text(encoding="utf-8")))
    problems = ["{} is written twice".format(n) for n in sorted(set(promised)) if promised.count(n) > 1]
    problems += ["{} has no test".format(n) for n in promised if n not in proven]
    problems += ["{} is tested but not promised".format(n) for n in sorted(proven - set(promised))]
    return problems if promised else ["CONTRAT.md promises nothing"]


def nothing_to_install():
    """@QG-23"""
    problems = []
    for name, tree in SOURCES.items():
        for node in ast.walk(tree):
            modules = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = [node.module]
            problems += ["{}:{} imports {}".format(name, node.lineno, m) for m in modules if m.split(".")[0] not in FROM_QGIS | STANDARD]
    return problems


def one_door_to_the_network():
    """@QG-18 net.py builds every request, so watching it is watching them all."""
    doors = {"QNetworkRequest", "QgsBlockingNetworkRequest", "QgsNetworkAccessManager", "QNetworkAccessManager", "QgsNetworkContentFetcher",
             "QgsFileDownloader", "urlopen", "HTTPConnection", "HTTPSConnection", "create_connection"}
    # The signer only adds a header to the requests QGIS makes itself; the
    # sign-in's own listener on 127.0.0.1 is woken by a connection to itself.
    allowed = {"align_connector/net.py", "align_connector/auth/request_signer.py", "align_connector/auth/loopback.py"}
    return [
        "{}:{} uses {}".format(name, node.lineno, node.func.id if isinstance(node.func, ast.Name) else node.func.attr)
        for name, tree in SOURCES.items() if name not in allowed
        for node in ast.walk(tree) if isinstance(node, ast.Call)
        and (getattr(node.func, "id", None) in doors or getattr(node.func, "attr", None) in doors)
    ]


def every_sentence_can_be_translated():
    """@QG-14 a sentence that does not go through tr() stays in English."""
    problems = []
    for name, tree in SOURCES.items():
        if name in NOT_SAID:
            continue
        excused = set()
        for node in ast.walk(tree):
            called = isinstance(node, ast.Call) and (getattr(node.func, "id", None) or getattr(node.func, "attr", None))
            if called in ("tr", "translate"):
                excused |= {id(child) for child in ast.walk(node)}
            elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
                excused.add(id(node.value))  # a docstring
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in excused:
                opens = re.match(r"[A-Z][\w’']* [\w ,“”{}]+ ?\w+", node.value)
                completed = "{" in node.value and re.search(r"[A-Za-z’']+ [a-z’']+ [a-z’']+", node.value)
                if (opens or completed) and node.value not in NAMES:
                    problems.append("{}:{} “{}”".format(name, node.lineno, node.value[:60]))
    return problems


def the_versions_promised_are_declared():
    """@QG-20"""
    metadata = configparser.ConfigParser(interpolation=None)
    metadata.read(PLUGIN / "metadata.txt", encoding="utf-8")
    declared = (metadata["general"]["qgisMinimumVersion"], metadata["general"]["qgisMaximumVersion"])
    return [] if declared == ("3.22", "4.99") else ["metadata.txt declares {}".format(declared)]


def main():
    failed = 0
    for test in (the_promises_and_the_tests_name_each_other, nothing_to_install, one_door_to_the_network,
                 every_sentence_can_be_translated, the_versions_promised_are_declared):
        problems = test()
        print(("FAIL " if problems else "ok   ") + test.__name__)
        for problem in problems:
            failed += 1
            print("       " + problem)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
