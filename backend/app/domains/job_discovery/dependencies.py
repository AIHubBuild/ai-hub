"""Job discovery authorization dependencies.

Admin source and company configuration requires both a verified email and
an active administrator. This is deliberately stricter than the existing
platform admin routes and does not change their behaviour.
"""

from fastapi import Depends

from app.core.access import require_admin, require_verified_email
from app.core.security import AuthUser


def require_job_discovery_admin(
    _verified: AuthUser = Depends(require_verified_email),
    admin: AuthUser = Depends(require_admin),
) -> AuthUser:
    return admin
