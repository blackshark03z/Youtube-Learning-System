"""Secure OAuth and bounded official YouTube acquisition."""

from .oauth import OAUTH_SCOPES, OAuthService
from .provider import GoogleYouTubeProvider
from .service import LiveAcquisitionService

__all__ = ["OAUTH_SCOPES", "OAuthService", "GoogleYouTubeProvider", "LiveAcquisitionService"]
