from __future__ import annotations

import argparse
import json
import mimetypes
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from .imports import MAX_INPUT_BYTES
from .live.oauth import OAuthCredentialStoreError, OAuthService
from .live.provider import GoogleYouTubeProvider
from .live.reporting import GoogleReportingProvider, ReportingService
from .live.secret_store import InMemorySecretStore, WindowsCredentialStore
from .live.service import LiveAcquisitionService
from .service import DataManagerService


MAX_REQUEST_BYTES = MAX_INPUT_BYTES + 128 * 1024
STATIC_ROOT = Path(__file__).with_name("static")
DAILY_METRICS_TEMPLATE = (
    "youtube_channel_id,video_id,observed_date,views,impressions,ctr,"
    "watch_time_minutes,average_view_duration_seconds,average_percentage_viewed,"
    "video_duration_seconds,subscriber_views,non_subscriber_views\n"
)
DAILY_METRICS_EXAMPLE = (
    DAILY_METRICS_TEMPLATE
    + "UC_SYNTHETIC_OWNER,video_001,2026-07-24,0,1200,2.5,45,90,50,180,10,90\n"
    + "UC_SYNTHETIC_OWNER,video_002,2026-07-25,325,,3.1,62,105,58,180,,\n"
)


class DataManagerHandler(BaseHTTPRequestHandler):
    server_version = "LearningDataManager/1.0"

    @property
    def service(self) -> DataManagerService:
        return self.server.service  # type: ignore[attr-defined]

    @property
    def oauth(self) -> OAuthService:
        return self.server.oauth  # type: ignore[attr-defined]

    @property
    def live(self) -> LiveAcquisitionService:
        return self.server.live  # type: ignore[attr-defined]

    @property
    def reporting(self) -> ReportingService:
        return self.server.reporting  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: object) -> None:
        # Request bodies and query values are deliberately excluded.
        print(f"{self.address_string()} - {fmt % args}")

    def end_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'",
        )
        super().end_headers()

    def _json(self, status: int, value: object) -> None:
        payload = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _body(self) -> dict[str, object]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValueError("invalid Content-Length") from exc
        if length <= 0:
            return {}
        if length > MAX_REQUEST_BYTES:
            raise ValueError("request exceeds the data-manager body limit")
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("Request JSON is malformed.") from None
        if not isinstance(body, dict):
            raise ValueError("JSON request body must be an object")
        return body

    def _download(self, filename: str, content_type: str, payload: bytes) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _parts(self) -> list[str]:
        return [unquote(part) for part in urlparse(self.path).path.split("/") if part]

    def do_GET(self) -> None:
        try:
            parsed = urlparse(self.path)
            parts = self._parts()
            if parsed.path == "/api/status":
                self._json(HTTPStatus.OK, {
                    "status": "READY",
                    "mode": "MANUAL_IMPORT_AND_BOUNDED_LIVE_ACQUISITION",
                    "network_collection": True,
                    "credential_access": self.oauth.client_status()["configured"],
                })
                return
            if parsed.path == "/api/oauth/status":
                self._json(HTTPStatus.OK, self.oauth.client_status())
                return
            if parsed.path == "/api/oauth/connections":
                self._json(HTTPStatus.OK, {"connections": self.oauth.list_connections()})
                return
            if parsed.path == "/api/oauth/discoveries":
                connection_id = parse_qs(parsed.query).get("connection_id", [""])[0]
                self._json(HTTPStatus.OK, {
                    "channels": self.live._discoveries().get("connections", {}).get(connection_id, {}).get("channels", [])
                })
                return
            if parsed.path == "/api/channels":
                self._json(HTTPStatus.OK, {"channels": self.service.list_channels()})
                return
            if parsed.path == "/api/datasets":
                channel_id = parse_qs(parsed.query).get("studio_channel_id", [None])[0]
                status = parse_qs(parsed.query).get("management_status", [None])[0]
                self._json(HTTPStatus.OK, {"datasets": self.service.list_datasets(channel_id, status)})
                return
            if parsed.path == "/api/jobs":
                self._json(HTTPStatus.OK, {
                    "jobs": self.service.list_collection_jobs(),
                })
                return
            if parsed.path == "/api/reporting/jobs":
                self._json(HTTPStatus.OK, {"jobs": self.reporting.list_jobs()})
                return
            if parsed.path == "/api/templates/daily_metrics.csv":
                self._download("owned_channel_daily_metrics_template.csv", "text/csv; charset=utf-8", DAILY_METRICS_TEMPLATE.encode("utf-8"))
                return
            if parsed.path == "/api/examples/daily_metrics.csv":
                self._download("owned_channel_daily_metrics_synthetic_example.csv", "text/csv; charset=utf-8", DAILY_METRICS_EXAMPLE.encode("utf-8"))
                return
            if len(parts) == 3 and parts[:2] == ["api", "datasets"]:
                self._json(HTTPStatus.OK, self.service.dataset_detail(parts[2]))
                return
            if len(parts) == 4 and parts[:2] == ["api", "live"] and parts[2] == "jobs":
                self._json(HTTPStatus.OK, self.live.job_status(parts[3]))
                return
            if len(parts) == 4 and parts[:2] == ["api", "exports"] and parts[3] == "download":
                export_dir = self.service.root / "exports" / parts[2].replace(":", "_")
                path = export_dir / "owned_channel_data_pack.zip"
                if not path.is_file():
                    raise ValueError("export was not found")
                payload = path.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", 'attachment; filename="owned_channel_data_pack.zip"')
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            if parsed.path == "/oauth/callback":
                query = parse_qs(parsed.query)
                try:
                    result = self.oauth.callback(
                        query.get("state", [""])[0],
                        query.get("code", [None])[0],
                        query.get("error", [None])[0],
                    )
                    self._html(
                        HTTPStatus.OK,
                        "<!doctype html><title>Learning System connected</title>"
                        "<h1>Google access connected</h1><p>You may close this window and return to Learning System.</p>"
                        f"<p>Connection status: {result['status']}</p>",
                    )
                except ValueError as exc:
                    self._html(
                        HTTPStatus.BAD_REQUEST,
                        "<!doctype html><title>Learning System OAuth</title>"
                        f"<h1>Connection was not completed</h1><p>{self._escape_html(str(exc))}</p>",
                    )
                return
            if parsed.path.startswith("/api/"):
                self._json(HTTPStatus.NOT_FOUND, {"error": "route not found"})
                return
            self._static(parsed.path)
        except ValueError as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except OAuthCredentialStoreError as exc:
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
        except Exception:
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "internal server error"})

    def do_POST(self) -> None:
        try:
            path = urlparse(self.path).path
            parts = self._parts()
            body = self._body()
            if path == "/api/oauth/configure":
                payload = body.get("client_config")
                if not isinstance(payload, dict):
                    raise ValueError("OAuth client configuration required")
                self._json(HTTPStatus.OK, self.oauth.configure_client(payload))
                return
            if path == "/api/oauth/connect":
                self._json(HTTPStatus.OK, self.oauth.begin())
                return
            if path == "/api/oauth/cancel":
                self._json(HTTPStatus.OK, self.oauth.cancel(str(body.get("state", "")) or None))
                return
            if path == "/api/oauth/disconnect":
                self._json(HTTPStatus.OK, self.oauth.disconnect(
                    str(body.get("connection_id", "")),
                    bool(body.get("revoke_google", False)),
                ))
                return
            if path == "/api/oauth/discover":
                result = self.live.discover_channels(
                    str(body.get("connection_id", "")),
                    int(body.get("request_budget", 20)),
                )
                self._json(HTTPStatus.OK, result)
                return
            if path == "/api/live/register":
                results = self.live.register_discovered_channels(
                    str(body.get("connection_id", "")),
                    [str(item) for item in body.get("channel_ids", [])],
                )
                self._json(HTTPStatus.OK, {"channels": results})
                return
            if path == "/api/live/estimate":
                self._json(HTTPStatus.OK, self.live.estimate(
                    str(body.get("connection_id", "")),
                    [str(item) for item in body.get("channel_ids", [])],
                    [str(item) for item in body.get("categories", [])],
                    int(body.get("retention_video_limit", 0)),
                ))
                return
            if path in {"/api/live/collect", "/api/live/resume"}:
                result = self.live.collect(
                    str(body.get("connection_id", "")),
                    str(body.get("studio_channel_id", "")),
                    str(body.get("start_date", "")),
                    str(body.get("end_date", "")),
                    [str(item) for item in body.get("categories", [])],
                    int(body.get("request_budget", 1)),
                    str(body.get("mode", "FULL")),
                    str(body.get("parent_dataset_id", "")) or None,
                    int(body.get("retention_video_limit", 0)),
                    str(body.get("resume_job_id", "")) or None,
                )
                self._json(HTTPStatus.CREATED, result)
                return
            if path == "/api/reporting/discover":
                self._json(HTTPStatus.OK, self.reporting.discover_report_types(
                    str(body.get("connection_id", "")),
                    int(body.get("request_budget", 10)),
                ))
                return
            if path == "/api/reporting/jobs":
                self._json(HTTPStatus.CREATED, self.reporting.create_or_reuse_job(
                    str(body.get("connection_id", "")),
                    str(body.get("studio_channel_id", "")),
                    str(body.get("report_type_id", "")),
                    str(body.get("start_date", "")),
                    str(body.get("end_date", "")),
                    int(body.get("request_budget", 10)),
                ))
                return
            if len(parts) == 5 and parts[:2] == ["api", "reporting"] and parts[2] == "jobs":
                if parts[4] == "refresh":
                    result = self.reporting.refresh_availability(
                        parts[3],
                        int(body.get("request_budget", 10)),
                    )
                elif parts[4] == "download":
                    result = self.reporting.download_available(
                        parts[3],
                        int(body.get("max_reports", 1)),
                        int(body.get("request_budget", 10)),
                    )
                elif parts[4] == "stop":
                    result = self.reporting.stop_polling(parts[3])
                else:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "route not found"})
                    return
                self._json(HTTPStatus.OK, result)
                return
            if path == "/api/channels":
                result = self.service.register_channel(
                    str(body.get("display_name", "")),
                    str(body.get("external_youtube_channel_id", "")) or None,
                    str(body.get("market", "")) or None,
                    str(body.get("language", "")) or None,
                )
                self._json(HTTPStatus.CREATED, result)
                return
            if len(parts) == 4 and parts[:2] == ["api", "channels"] and parts[3] == "metadata":
                result = self.service.update_channel_metadata(
                    parts[2],
                    str(body.get("display_name", "")),
                    str(body.get("market", "")) or None,
                    str(body.get("language", "")) or None,
                )
                self._json(HTTPStatus.OK, result)
                return
            if path == "/api/import/preview":
                result = self.service.preview_import(
                    str(body.get("studio_channel_id", "")),
                    str(body.get("filename", "")),
                    str(body.get("content", "")),
                )
                self._json(HTTPStatus.OK, result)
                return
            if path == "/api/import/confirm":
                result = self.service.confirm_import(
                    str(body.get("studio_channel_id", "")),
                    str(body.get("filename", "")),
                    str(body.get("content", "")),
                    str(body.get("expected_source_sha256", "")),
                    str(body.get("collection_mode", "FULL")),
                )
                self._json(HTTPStatus.CREATED, result)
                return
            if len(parts) == 4 and parts[:2] == ["api", "datasets"] and parts[3] == "archive-request":
                result = self.service.request_archive(parts[2], str(body.get("reason", "")))
                self._json(HTTPStatus.CREATED, result)
                return
            if path == "/api/exports":
                raw_ids = body.get("dataset_ids", [])
                if not isinstance(raw_ids, list):
                    raise ValueError("dataset_ids must be a list")
                result = self.service.create_export([str(item) for item in raw_ids])
                result["download_url"] = f"/api/exports/{result['manifest']['export_id']}/download"
                result.pop("zip_path", None)
                self._json(HTTPStatus.CREATED, result)
                return
            self._json(HTTPStatus.NOT_FOUND, {"error": "route not found"})
        except ValueError as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except OAuthCredentialStoreError as exc:
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
        except Exception:
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "internal server error"})

    def _static(self, request_path: str) -> None:
        name = "index.html" if request_path in {"", "/"} else request_path.lstrip("/")
        if name not in {"index.html", "app.js", "style.css"}:
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        path = STATIC_ROOT / name
        payload = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _html(self, status: int, content: str) -> None:
        payload = content.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    @staticmethod
    def _escape_html(value: str) -> str:
        return (
            value.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
            .replace("'", "&#39;")
        )


class LearningDataManagerServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        service: DataManagerService,
        oauth: OAuthService | None = None,
        live: LiveAcquisitionService | None = None,
        reporting: ReportingService | None = None,
    ):
        super().__init__(address, DataManagerHandler)
        self.service = service
        self.oauth = oauth or OAuthService(
            service.root,
            port=address[1],
            store=InMemorySecretStore(),
            browser_open=lambda _url: False,
        )
        self.live = live or LiveAcquisitionService(
            service,
            self.oauth,
            lambda connection_id: (_ for _ in ()).throw(
                ValueError("live provider is not configured for this server")
            ),
        )
        self.reporting = reporting or ReportingService(
            service,
            self.oauth,
            lambda connection_id: (_ for _ in ()).throw(
                ValueError("Reporting provider is not configured for this server")
            ),
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Learning System owned-channel data manager")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8767)
    parser.add_argument("--runtime-root", default=None)
    args = parser.parse_args(argv)
    if args.host not in {"127.0.0.1", "localhost"}:
        parser.error("the owned-channel data manager may bind only to loopback")
    service = DataManagerService(args.runtime_root)
    oauth = OAuthService(
        service.root,
        port=args.port,
        store=WindowsCredentialStore(),
    )
    server = LearningDataManagerServer(
        (args.host, args.port),
        service,
        oauth=oauth,
        live=LiveAcquisitionService(
            service,
            oauth,
            lambda connection_id: GoogleYouTubeProvider(oauth, connection_id),
        ),
        reporting=ReportingService(
            service,
            oauth,
            lambda connection_id: GoogleReportingProvider(oauth, connection_id),
        ),
    )
    print(f"Learning data manager listening on http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
