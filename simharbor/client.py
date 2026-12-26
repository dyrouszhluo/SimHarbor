"""Minimal Python SDK. Deliberately scoped to the local loopback gateway."""

import http.client
import os
import re
from urllib.parse import urlsplit

from .common import encode, parse_json
from .errors import Failure, require


class Client:
    def __init__(self, url=None, token=None, timeout=3600):
        try:
            parsed = urlsplit(url or os.environ.get("SIMHARBOR_URL", ""))
            port = parsed.port
        except (ValueError, UnicodeError):
            raise Failure("INVALID_ARGUMENT", "Expected the local SimHarbor URL.") from None
        require(
            parsed.scheme == "http"
            and parsed.hostname == "127.0.0.1"
            and port
            and parsed.netloc == f"127.0.0.1:{parsed.port}"
            and parsed.path in ("", "/")
            and not parsed.query,
            "local SIMHARBOR_URL",
        )
        self.port = parsed.port
        self.token = token or parsed.fragment or os.environ.get("SIMHARBOR_TOKEN")
        self.timeout = timeout
        require(
            isinstance(self.token, str) and re.fullmatch(r"[a-zA-Z0-9_-]+", self.token),
            "SIMHARBOR_TOKEN or private console URL",
        )

    def _request(self, method, path, data=None, stream=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=self.timeout)
        try:
            headers = {"Authorization": "Bearer " + self.token, "Content-Type": "application/json"}
            connection.request(method, path, data, headers)
            response = connection.getresponse()
            if response.status == 200 and method == "GET":
                if stream is None:
                    return response.read()
                expected = response.length
                total = 0
                for chunk in iter(lambda: response.read(512 * 1024), b""):
                    try:
                        size = stream.write(chunk)
                    except OSError:
                        raise Failure("WRITE_FAILED", "Unable to save evidence to this stream.", 4) from None
                    if size != len(chunk):
                        raise Failure("WRITE_FAILED", "Evidence stream accepted only part of the response.", 4)
                    total += size
                if expected is not None and total != expected:
                    raise Failure("CONNECTION_LOST", "Evidence file was truncated. Discard the partial file.", 4)
                return total
            result = parse_json(response.read())
            if not result["ok"]:
                error = result["error"]
                raise Failure(error.pop("code"), error.pop("message"), result.get("exitCode", 3), **error)
            return result["data"]
        except (OSError, http.client.HTTPException) as exc:
            raise Failure(
                "CONNECTION_LOST",
                "Check the worker and request receipt.",
                4,
                written="unknown" if method == "POST" else "none",
            ) from exc
        finally:
            connection.close()

    def call(self, op, args=None, request_id=None):
        request = {"op": op, "args": {} if args is None else args}
        if request_id is not None:
            request["requestId"] = request_id
        return self._request("POST", "/v1/call", encode(request).encode())

    def frame(self):
        return self._request("GET", "/v1/frame.jpg")

    def evidence(self, path, stream=None):
        """Load a proof image, review, screenshot or video. Pass a binary stream for large recordings."""
        from .api import CAPTURE, PROOF, REVIEW, VIDEO

        require(
            type(path) is str and any(rule.fullmatch(path) for rule in (CAPTURE, PROOF, REVIEW, VIDEO)),
            "evidence URL path",
        )
        return self._request("GET", path, stream=stream)
