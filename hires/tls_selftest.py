"""Release-build probe: does the built app check server certificates?

The release workflow starts the built app with ``ORPHEUS_TLS_SELFTEST`` set to
two URLs: a local test server with a certificate nobody trusts, and a real
HTTPS site. The app must refuse the first and reach the second -- so the check
is on *and* the certificate store (certifi on macOS) works. gui.py runs this
before anything else and exits with its result; a normal start never gets here.
"""

from __future__ import annotations

import ssl
import urllib.error
import urllib.request

ENV_NAME = "ORPHEUS_TLS_SELFTEST"


def _outcome(url: str, timeout: float) -> str:
    try:
        urllib.request.urlopen(url, timeout=timeout).close()
        return "accepted"
    except urllib.error.HTTPError:
        return "accepted"  # the TLS handshake worked, the server merely answered with an error status
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, ssl.SSLCertVerificationError):
            return "refused"
        return f"error {type(exc.reason).__name__}: {exc.reason}"
    except ssl.SSLCertVerificationError:
        return "refused"
    except OSError as exc:
        return f"error {type(exc).__name__}: {exc}"


def run(value: str, timeout: float = 15.0) -> int:
    """``value`` = "<untrusted url> <trusted url>"; 0 if the first is refused and the second reached."""
    parts = value.split()
    if len(parts) != 2:
        print(f"[TLS selftest] {ENV_NAME} needs two URLs: untrusted and trusted")
        return 2
    untrusted, trusted = parts
    first, second = _outcome(untrusted, timeout), _outcome(trusted, timeout)
    print(f"[TLS selftest] untrusted {untrusted}: {first}")
    print(f"[TLS selftest] trusted {trusted}: {second}")
    return 0 if (first, second) == ("refused", "accepted") else 1
