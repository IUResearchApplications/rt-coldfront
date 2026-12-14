# SPDX-FileCopyrightText: (C) ColdFront Authors
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Diagnostics for intermittent OIDC login failures.

Covers two failure modes that only happen sometimes:

1. Clock skew: mozilla-django-oidc validates the iat/nbf/exp claims with zero
   leeway, so even sub-second clock skew between ColdFront and the OIDC provider
   can intermittently reject logins with
   jwt.exceptions.ImmatureSignatureError. The token diagnostics mixin logs the
   token's time claims next to the local clock at the moment validation fails so
   the skew can be measured. It never changes validation behavior.

2. Lost/replayed login state: the callback view logs the session's "oidc_states"
   contents whenever the state returned by the provider cannot be verified, so a
   replayed callback can be told apart from a replaced/lost session.
"""

import logging
import time
from datetime import datetime, timezone

import jwt
from django.core.exceptions import SuspiciousOperation
from mozilla_django_oidc.auth import OIDCAuthenticationBackend
from mozilla_django_oidc.views import OIDCAuthenticationCallbackView

logger = logging.getLogger(__name__)

TIME_CLAIMS = ("iat", "nbf", "exp")


class OIDCTokenDiagnosticsMixin:
    """Log provider vs. local clock details when id_token validation fails."""

    def verify_token(self, token, **kwargs):
        try:
            payload = super().verify_token(token, **kwargs)
        except jwt.PyJWTError as exc:
            try:
                self._log_time_diagnostics(token, exc)
            except Exception:
                logger.exception("Failed to collect OIDC token timing diagnostics")
            raise
        try:
            self._log_token_skew(payload)
        except Exception:
            logger.exception("Failed to collect OIDC token timing diagnostics")
        return payload

    def _log_token_skew(self, payload):
        now = time.time()
        iat = payload.get("iat")
        skew = f" skew(iat-now)={int(iat) - now:+.3f}s" if iat is not None else ""
        logger.debug(
            "OIDC id_token validated: now=%s iat=%s%s",
            self._iso_utc(now),
            self._iso_utc(iat),
            skew,
        )

    def _log_time_diagnostics(self, token, exc):
        now = time.time()

        # Decode the rejected token without verifying anything so we can
        # inspect the claims that triggered the failure.
        claims = {}
        header = {}
        try:
            claims = jwt.decode(
                token,
                options={
                    "verify_signature": False,
                    "verify_exp": False,
                    "verify_nbf": False,
                    "verify_iat": False,
                    "verify_aud": False,
                },
            )
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            pass

        parts = ["now={} ({} epoch, local {})".format(self._iso_utc(now), f"{now:.3f}", self._iso_local(now))]
        for claim in TIME_CLAIMS:
            value = claims.get(claim)
            if value is None:
                parts.append(f"{claim}=absent")
            else:
                parts.append(
                    "{}={} ({} epoch, {}, {:+.3f}s vs local clock)".format(
                        claim,
                        int(value),
                        value,
                        self._iso_utc(value),
                        int(value) - now,
                    )
                )
        if header:
            parts.append(f"alg={header.get('alg')} kid={header.get('kid')}")

        request = getattr(self, "request", None)
        if request is not None:
            parts.append(f"path={getattr(request, 'path', '')} remote_addr={request.META.get('REMOTE_ADDR')}")

        logger.error("OIDC id_token time validation failed (%s): %s", exc, " | ".join(parts))

    @staticmethod
    def _iso_utc(ts):
        if ts is None:
            return "absent"
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat()

    @staticmethod
    def _iso_local(ts):
        if ts is None:
            return "absent"
        return datetime.fromtimestamp(ts).astimezone().isoformat()


class OIDCDiagnosticAuthenticationBackend(OIDCTokenDiagnosticsMixin, OIDCAuthenticationBackend):
    """Drop-in replacement for mozilla_django_oidc's backend with timing diagnostics."""


class OIDCDiagnosticCallbackView(OIDCAuthenticationCallbackView):
    """Callback view that logs session details when OIDC state verification fails.

    The parent view raises SuspiciousOperation when the state returned by the
    provider is missing from the session's "oidc_states" mapping. This happens
    when the callback URL is replayed after the state was already consumed
    (browser refresh/back/double load), or when the session presented at the
    callback differs from the one that started the flow. The parent also
    silently redirects to the failure URL when the session has no
    "oidc_states" at all. Both cases are logged here so they can be told apart.
    """

    def get(self, request, *args, **kwargs):
        if "code" in request.GET and "state" in request.GET:
            self._log_missing_states(request)
        try:
            return super().get(request, *args, **kwargs)
        except SuspiciousOperation as exc:
            self._log_state_diagnostics(request, exc)
            raise

    def _log_missing_states(self, request):
        if "oidc_states" in request.session:
            return
        logger.warning(
            "OIDC callback arrived with code/state but no `oidc_states` in session "
            "(session lost, expired, or replaced): %s",
            self._request_parts(request),
        )

    def _log_state_diagnostics(self, request, exc):
        states = request.session.get("oidc_states")
        if not isinstance(states, dict):
            logger.warning(
                "OIDC callback state verification failed (%s): `oidc_states` missing or invalid: %s",
                exc,
                self._request_parts(request),
            )
            return

        now = time.time()
        remaining = []
        for state, data in states.items():
            added_on = data.get("added_on") if isinstance(data, dict) else None
            if isinstance(added_on, (int, float)):
                remaining.append(f"{str(state)[:8]}... age={now - added_on:.1f}s")
            else:
                remaining.append(f"{str(state)[:8]}...")

        logger.warning(
            "OIDC callback state verification failed (%s): state=%s... not found among %d session state(s) [%s]: %s",
            exc,
            str(request.GET.get("state", ""))[:8],
            len(states),
            ", ".join(remaining) or "empty",
            self._request_parts(request),
        )

    @staticmethod
    def _request_parts(request):
        return (
            f"session_key={request.session.session_key or 'none'} "
            f"authenticated={getattr(getattr(request, 'user', None), 'is_authenticated', False)} "
            f"path={request.path} remote_addr={request.META.get('REMOTE_ADDR')} "
            f"referer={request.META.get('HTTP_REFERER', 'none')}"
        )
