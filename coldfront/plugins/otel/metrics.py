# SPDX-FileCopyrightText: (C) ColdFront Authors
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""OpenTelemetry metrics for the otel plugin, exported via OTLP like the spans."""

import os
import threading

from opentelemetry import metrics
from opentelemetry.metrics import Observation

meter = metrics.get_meter(__name__)

_open_lock = threading.Lock()
_open_count = 0
_tracking_installed = False


def _note_connection_opened():
    global _open_count
    with _open_lock:
        _open_count += 1


def _note_connection_closed():
    global _open_count
    with _open_lock:
        if _open_count > 0:
            _open_count -= 1


def _reset_tracking_after_fork():
    # Forked workers (gunicorn, django-q2) must not inherit the parent's count,
    # and a lock held by a parent thread at fork time would stay locked in the
    # child, so both are replaced rather than mutated.
    global _open_lock, _open_count
    _open_lock = threading.Lock()
    _open_count = 0


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_tracking_after_fork)


def _observe_db_connections(options):
    with _open_lock:
        open_count = _open_count
    yield Observation(open_count)


db_connections_open = meter.create_observable_gauge(
    "coldfront.db.connections.open",
    callbacks=[_observe_db_connections],
    description="Database connections currently open in this process",
    unit="{connection}",
)

db_connections_created = meter.create_counter(
    "coldfront.db.connections.created",
    description="Database connections opened since process start",
    unit="{connection}",
)


def track_db_connections():
    """Count open connections via events instead of polling django.db.connections.

    Connection state is thread-local, and the gauge callback runs on the
    metrics export thread, so polling would always report zero.
    """
    global _tracking_installed
    if _tracking_installed:
        return
    _tracking_installed = True

    from django.db.backends.base.base import BaseDatabaseWrapper
    from django.db.backends.signals import connection_created

    def _on_connection_created(sender, connection, **kwargs):
        db_connections_created.add(1, {"db.alias": connection.alias})
        _note_connection_opened()

    connection_created.connect(_on_connection_created, dispatch_uid="otel.db.connection_created", weak=False)

    original_close = BaseDatabaseWrapper.close

    def _tracked_close(self):
        # Mirror close()'s own early return: only a real close disposes a raw
        # connection, anything else must not decrement.
        will_close = self.connection is not None and not self.closed_in_transaction
        try:
            original_close(self)
        finally:
            if will_close:
                _note_connection_closed()

    BaseDatabaseWrapper.close = _tracked_close


view_requests_total = meter.create_counter(
    "coldfront.view.requests",
    description="Requests handled by ColdFront views",
    unit="{request}",
)

view_request_duration_seconds = meter.create_histogram(
    "coldfront.view.request.duration",
    description="Time spent inside a ColdFront view",
    unit="s",
)

ldap_operations_total = meter.create_counter(
    "coldfront.ldap.operations",
    description="LDAP operations performed via ldap3",
    unit="{operation}",
)

ldap_operation_duration_seconds = meter.create_histogram(
    "coldfront.ldap.operation.duration",
    description="Duration of LDAP operations via ldap3",
    unit="s",
)
