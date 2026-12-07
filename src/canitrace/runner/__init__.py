"""The sandbox runner: one subject, one layer, one scenario, sealed off (ADR-0006, ADR-0012).

``plan`` turns a run into exact docker argv without touching Docker, ``policy`` holds the
hardening rules every container must meet, ``execute`` drives the docker CLI and ``evidence``
writes the run manifest and the evidence index.
"""
