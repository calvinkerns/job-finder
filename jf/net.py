"""Small HTTP helper on top of urllib: JSON in/out, retries, gzip."""

import gzip
import json
import os
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request

UA = "job-finder/0.1 (personal job search tool)"


class NotFound(Exception):
    pass


class FetchError(Exception):
    pass


class BadReply(FetchError, ValueError):
    """The site answered, but with a web page instead of data."""


_ctx = None
_ctx_lock = threading.Lock()


def _ssl_context():
    """Default certificate store plus the Mac's own root certificates.

    Some Python builds ship an older certificate file that is missing newer roots
    (e.g. DigiCert's G5 root used by Recruitee). macOS has them in its system
    keychain, so add those once and keep verifying certificates as usual."""
    global _ctx
    with _ctx_lock:
        if _ctx is None:
            ctx = ssl.create_default_context()
            keychain = "/System/Library/Keychains/SystemRootCertificates.keychain"
            if os.path.exists(keychain):
                try:
                    pem = subprocess.run(["security", "find-certificate", "-a", "-p", keychain],
                                         capture_output=True, text=True, timeout=20).stdout
                    if "BEGIN CERTIFICATE" in pem:
                        ctx.load_verify_locations(cadata=pem)
                except (OSError, subprocess.SubprocessError, ssl.SSLError):
                    pass
            _ctx = ctx
        return _ctx


def fetch(url, *, data=None, headers=None, timeout=25, retries=2):
    """Return the response body as bytes. Raises NotFound on 404/410."""
    hdrs = {"User-Agent": UA, "Accept": "application/json", "Accept-Encoding": "gzip"}
    if headers:
        hdrs.update(headers)
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        hdrs["Content-Type"] = "application/json"
    last = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=body, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return raw
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                raise NotFound(url) from None
            last = FetchError(f"HTTP {e.code} for {url}")
            if e.code not in (429, 500, 502, 503, 504):
                raise last from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = FetchError(f"{type(e).__name__} for {url}: {e}")
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    raise last


def get_json(url, **kw):
    body = fetch(url, **kw)
    try:
        return json.loads(body)
    except ValueError:   # e.g. Workday's "back soon" page, sent as if all were well
        raise BadReply(f"not JSON from {url}: {body[:60]!r}") from None
