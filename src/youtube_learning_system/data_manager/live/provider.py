from __future__ import annotations

import time
from typing import Any, Callable, Protocol

import requests

from .oauth import OAuthService


YOUTUBE_DATA_ROOT = "https://www.googleapis.com/youtube/v3"
YOUTUBE_ANALYTICS_ROOT = "https://youtubeanalytics.googleapis.com/v2"


class ProviderError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, retryable: bool = False, unsupported: bool = False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.unsupported = unsupported


class ProviderClient(Protocol):
    def list_channels(self, page_token: str | None = None) -> dict[str, Any]: ...
    def channel_details(self, channel_id: str) -> dict[str, Any]: ...
    def list_uploads(self, playlist_id: str, page_token: str | None = None) -> dict[str, Any]: ...
    def video_details(self, video_ids: list[str]) -> dict[str, Any]: ...
    def analytics_report(self, params: dict[str, str]) -> dict[str, Any]: ...


class GoogleYouTubeProvider:
    """Read-only adapter for official YouTube Data and targeted Analytics APIs."""

    def __init__(
        self,
        oauth: OAuthService,
        connection_id: str,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.oauth = oauth
        self.connection_id = connection_id
        self.session = session or requests.Session()
        self.sleep = sleep
        self.request_count = 0

    def _get(self, root: str, path: str, params: dict[str, Any]) -> dict[str, Any]:
        token = self.oauth.access_token(self.connection_id)
        response = self._request(root, path, params, token)
        if response.status_code == 401:
            token = self.oauth.refresh_access_token(self.connection_id)
            response = self._request(root, path, params, token)
        if response.status_code in {408, 429} or response.status_code >= 500:
            raise ProviderError("official YouTube request is retryable", response.status_code, retryable=True)
        if response.status_code in {401, 403}:
            raise ProviderError("official YouTube authorization or permission failed", response.status_code, unsupported=True)
        if response.status_code >= 400:
            raise ProviderError("official YouTube request was rejected", response.status_code, unsupported=True)
        payload = response.json()
        if not isinstance(payload, dict):
            raise ProviderError("official YouTube response was not an object")
        return payload

    def _request(self, root: str, path: str, params: dict[str, Any], token: str) -> requests.Response:
        self.request_count += 1
        return self.session.get(
            f"{root}/{path}",
            params=params,
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        )

    def list_channels(self, page_token: str | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {
            "part": "id,snippet,contentDetails,statistics,status",
            "mine": "true",
            "maxResults": 50,
        }
        if page_token:
            params["pageToken"] = page_token
        return self._get(YOUTUBE_DATA_ROOT, "channels", params)

    def channel_details(self, channel_id: str) -> dict[str, Any]:
        return self._get(YOUTUBE_DATA_ROOT, "channels", {
            "part": "id,snippet,contentDetails,statistics,status",
            "id": channel_id,
        })

    def list_uploads(self, playlist_id: str, page_token: str | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {
            "part": "snippet,contentDetails",
            "playlistId": playlist_id,
            "maxResults": 50,
        }
        if page_token:
            params["pageToken"] = page_token
        return self._get(YOUTUBE_DATA_ROOT, "playlistItems", params)

    def video_details(self, video_ids: list[str]) -> dict[str, Any]:
        if not video_ids or len(video_ids) > 50:
            raise ValueError("video detail batches must contain 1 to 50 IDs")
        return self._get(YOUTUBE_DATA_ROOT, "videos", {
            "part": "snippet,contentDetails,statistics,status",
            "id": ",".join(video_ids),
            "maxResults": 50,
        })

    def analytics_report(self, params: dict[str, str]) -> dict[str, Any]:
        return self._get(YOUTUBE_ANALYTICS_ROOT, "reports", params)
