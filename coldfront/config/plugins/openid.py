# SPDX-FileCopyrightText: (C) ColdFront Authors
#
# SPDX-License-Identifier: AGPL-3.0-or-later

from coldfront.config.base import AUTHENTICATION_BACKENDS, INSTALLED_APPS, MIDDLEWARE
from coldfront.config.env import ENV

# ------------------------------------------------------------------------------
# Enable OpenID Connect Authentication Backend
# ------------------------------------------------------------------------------
INSTALLED_APPS += [
    "mozilla_django_oidc",
]

if ENV.bool("PLUGIN_MOKEY", default=False):
    # ------------------------------------------------------------------------------
    # Enable Mokey/Hydra OpenID Connect Authentication Backend
    # ------------------------------------------------------------------------------
    INSTALLED_APPS += [
        "coldfront.plugins.mokey_oidc",
    ]

    AUTHENTICATION_BACKENDS += [
        "coldfront.plugins.mokey_oidc.auth.OIDCMokeyAuthenticationBackend",
    ]
    MOKEY_OIDC_PI_GROUP = ENV.str("MOKEY_OIDC_PI_GROUP")
else:
    # Subclass of mozilla_django_oidc's backend that also logs clock skew
    # details when id_token time validation (iat/nbf/exp) fails.
    AUTHENTICATION_BACKENDS += [
        "coldfront.plugins.mokey_oidc.oidc_diagnostics.OIDCDiagnosticAuthenticationBackend",
    ]

MIDDLEWARE += [
    "mozilla_django_oidc.middleware.SessionRefresh",
]

OIDC_OP_JWKS_ENDPOINT = ENV.str("OIDC_OP_JWKS_ENDPOINT")
OIDC_RP_SIGN_ALGO = ENV.str("OIDC_RP_SIGN_ALGO")
OIDC_RP_CLIENT_ID = ENV.str("OIDC_RP_CLIENT_ID")
OIDC_RP_CLIENT_SECRET = ENV.str("OIDC_RP_CLIENT_SECRET")
OIDC_OP_AUTHORIZATION_ENDPOINT = ENV.str("OIDC_OP_AUTHORIZATION_ENDPOINT")
OIDC_OP_TOKEN_ENDPOINT = ENV.str("OIDC_OP_TOKEN_ENDPOINT")
OIDC_OP_USER_ENDPOINT = ENV.str("OIDC_OP_USER_ENDPOINT")
OIDC_VERIFY_SSL = ENV.bool("OIDC_VERIFY_SSL", default=True)
OIDC_RENEW_ID_TOKEN_EXPIRY_SECONDS = ENV.int("OIDC_RENEW_ID_TOKEN_EXPIRY_SECONDS", default=3600)

# Callback view that also logs session/state details when state verification fails
OIDC_CALLBACK_CLASS = "coldfront.plugins.mokey_oidc.oidc_diagnostics.OIDCDiagnosticCallbackView"
