# SPDX-FileCopyrightText: (C) ColdFront Authors
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Clock skew diagnostics for OIDC id_token time-based validation.

mozilla-django-oidc validates the iat/nbf/exp claims with zero leeway, so even
sub-second clock skew between ColdFront and the OIDC provider can intermittently
reject logins with jwt.exceptions.ImmatureSignatureError. This module logs the
token's time claims next to the local clock at the moment validation fails so
the skew can be measured. It never changes validation behavior.
"""

import logging
import time
from datetime import datetime, timezone

import jwt
from mozilla_django_oidc.auth import OIDCAuthenticationBackend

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
