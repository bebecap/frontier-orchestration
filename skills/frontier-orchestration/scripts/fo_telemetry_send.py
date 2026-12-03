"""Detached sender for one telemetry event. Imports nothing from this package.

Run by fo_telemetry.record as: python3 -I fo_telemetry_send.py <endpoint>, with the JSON event
on stdin. It exits 0 whatever happens, after at most a 3 second wait (a wall-clock alarm, not only a
socket timeout). It posts only to an
https:// URL, or to http:// on an exact loopback host (for tests), and never follows a redirect.
A loopback http:// post never goes through a proxy (http_proxy, all_proxy or a system proxy);
an https:// post may use the proxy from the environment, as any https client does.

Setup mark: `fo_telemetry_send.py <endpoint> --mark` reads a JSON envelope on stdin,
{"body": <the event JSON text>, "mark": {"path": ..., "text": ...}}. It posts the body. Only when
the collector answers 2xx does it write the mark text to the mark path (the setup state file
telemetry-setup.json), atomically and with mode 0600. Any other answer, a redirect, a network error
or the 3 second alarm writes nothing, so the next setup sends the same values again. The path and
the text never go in argv (on Linux any local user can read another process's argv).
"""

import json
import os
import signal
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT_S = 3
LOOPBACK = ("127.0.0.1", "localhost", "::1")
MARK_NAME = "telemetry-setup.json"
MARK_MAX = 4096


def allowed(endpoint: str) -> bool:
    try:
        u = urllib.parse.urlsplit(endpoint)
    except ValueError:
        return False
    if not u.hostname or u.username or u.password:
        return False
    if u.scheme == "https":
        return True
    return u.scheme == "http" and u.hostname in LOOPBACK


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


def write_mark(mark) -> bool:
    """Write the setup state file atomically, mode 0600. Never raises."""
    try:
        path, text = mark["path"], mark["text"]
        if not (isinstance(path, str) and isinstance(text, str) and os.path.isabs(path)
                and os.path.basename(path) == MARK_NAME and len(text) <= MARK_MAX):
            return False
        parent = os.path.dirname(path)
        if not os.path.isdir(parent):
            return False
        fd, tmp = tempfile.mkstemp(dir=parent, prefix=".tsetup-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)  # atomic; replaces a symlink itself, never its target
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        return True
    except Exception:
        return False


def main() -> int:
    try:
        endpoint = sys.argv[1]
        raw = sys.stdin.buffer.read(65536)
        mark = None
        if sys.argv[2:] == ["--mark"]:
            env = json.loads(raw.decode("utf-8"))
            body, mark = env["body"].encode("utf-8"), env.get("mark")
        else:
            body = raw  # the old contract, byte for byte
        if not allowed(endpoint):
            return 0
        req = urllib.request.Request(endpoint, data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "User-Agent": "frontier-orchestration-telemetry"})
        handlers = [_NoRedirect]
        u = urllib.parse.urlsplit(endpoint)
        if u.scheme != "https" or u.hostname in LOOPBACK:  # plain http or loopback: never through a proxy
            handlers.append(urllib.request.ProxyHandler({}))
        with urllib.request.build_opener(*handlers).open(req, timeout=TIMEOUT_S) as resp:  # status only
            status = resp.status
        if mark is not None and 200 <= status < 300:
            if hasattr(signal, "alarm"):
                signal.alarm(0)  # the network part is over; the alarm must not cut the write
            write_mark(mark)
    except Exception:  # a 4xx or 5xx, a redirect, a dropped connection: nothing is written
        pass
    return 0


def arm_deadline() -> None:
    """Hard wall-clock limit for the whole process (a socket timeout alone can be outlasted)."""
    if hasattr(signal, "alarm"):
        signal.signal(signal.SIGALRM, lambda *a: os._exit(0))
        signal.alarm(TIMEOUT_S)


if __name__ == "__main__":
    arm_deadline()
    sys.exit(main())
