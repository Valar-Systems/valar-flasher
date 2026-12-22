#!/usr/bin/env python3
"""scan_image.py here must be byte-for-byte the Blipscope repo's.

Two comparisons, LF-normalised (git stores LF):
  1. against the file at the commit recorded in scan_image.SOURCE.json -- proves the
     copy is faithful to a real upstream version;
  2. against valar-scopes MAIN -- fails when upstream has moved on, so the copy
     cannot quietly go stale.

A side that cannot be read is never a pass. Any failed read (a 404, any other HTTP
status, a network error, a timeout) is CANNOT OBSERVE, exit 2: nothing was compared,
and the check says so. (A missing file at main used to pass as "upstream PR not
merged -- not drift"; once upstream stopped serving the file, that pass would have
held for ever while comparing nothing.) A difference on a side that WAS read is
exit 1, and wins over 2.

    python tools/check_vendored_scan.py [--selftest] [--main-ref REF]

--main-ref (default main) names the ref for comparison 2, so the unreadable-main
case can be shown red on the real network.
"""
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# This check's User-Agent takes the standing form name/ver (support address). The selftest checks the header fetch
# SENDS against UA_RULE, whole string, so neither this constant nor the call site can drift back to a bare name unnoticed.
USER_AGENT = "valar-flasher-ci/1 (support@valarsystems.com)"
UA_RULE = r"[a-z0-9-]+/\S+ \(support@valarsystems\.com\)"


def fetch(repo, ref, path, opener=urllib.request.urlopen):
    """(bytes, None) on a 200; (None, reason) on ANY failed read. Never raises for one."""
    url = f"https://raw.githubusercontent.com/{repo}/{ref}/{path}"
    try:
        with opener(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=30) as r:
            if r.status != 200:
                return None, f"HTTP {r.status}"
            return r.read(), None
    except urllib.error.HTTPError as e:  # before URLError: it is one
        return None, f"HTTP {e.code}"
    # a timeout is an OSError; a cut-short body (IncompleteRead) is an HTTPException; a bad URL is a ValueError
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
        return None, f"{type(e).__name__}: {getattr(e, 'reason', e)}"


def norm(b):
    return b.replace(b"\r\n", b"\n")


def verdict(local, at_commit, at_main, why_commit="unreadable", why_main="unreadable"):
    """(exit code, lines): 0 identical to both; 1 a side that was read differs;
    2 a side could not be read and nothing that was read differs. Pure, so the
    selftest can drive every branch."""
    lines, differs, blind = [], False, False
    if at_commit is None:
        blind = True
        lines.append(f"CANNOT OBSERVE the recorded upstream commit ({why_commit}) -- not compared; "
                     "check SOURCE and the network")
    elif norm(local) != norm(at_commit):
        differs = True
        lines.append("DIFFERS from the recorded upstream commit -- it was edited here; change it upstream")
    else:
        lines.append("identical to the recorded upstream commit")
    if at_main is None:
        blind = True
        lines.append(f"CANNOT OBSERVE valar-scopes main ({why_main}) -- not compared, so not a pass")
    elif norm(local) != norm(at_main):
        differs = True
        lines.append("DIFFERS from valar-scopes main -- upstream moved; re-vendor and update SOURCE")
    else:
        lines.append("identical to valar-scopes main")
    return (1 if differs else 2 if blind else 0), lines


class _Resp:
    def __init__(self, body, status=200, read_exc=None):
        self.body, self.status, self.read_exc = body, status, read_exc

    def read(self):
        if self.read_exc is not None:
            raise self.read_exc
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _opener(exc=None, body=b"x", status=200, read_exc=None):
    def op(req, timeout):
        if exc is not None:
            raise exc
        return _Resp(body, status, read_exc)
    return op


def _http(code):
    return urllib.error.HTTPError("https://example.invalid/", code, "x", {}, None)


def selftest():
    a, b = b"x = 1\n", b"x = 2\n"
    cases = [("clean", (a, a, a), 0), ("crlf is not drift", (a.replace(b"\n", b"\r\n"), a, a), 0),
             ("edited locally", (b, a, a), 1), ("upstream moved", (a, a, b), 1),
             ("main unreadable is not a pass", (a, a, None), 2), ("recorded commit unreadable", (a, None, a), 2),
             ("both unreadable", (a, None, None), 2), ("edited locally and main unreadable", (b, a, None), 1)]
    bad = 0
    for name, args, want in cases:
        got = verdict(*args)[0]
        bad += got != want
        print(f"  {'PASS' if got == want else 'FAIL'}  {name}: exit {got}, want {want}")
    reads = [("fetch 200", _opener(body=b"x"), (b"x", None)),
             ("fetch 404", _opener(_http(404)), (None, "HTTP 404")),
             ("fetch 403", _opener(_http(403)), (None, "HTTP 403")),
             ("fetch 500", _opener(_http(500)), (None, "HTTP 500")),
             ("fetch URLError", _opener(urllib.error.URLError("no route")), (None, "URLError: no route")),
             ("fetch timeout", _opener(TimeoutError("timed out")), (None, "TimeoutError: timed out")),
             ("fetch 206", _opener(status=206), (None, "HTTP 206")),
             ("fetch 200, body read fails", _opener(read_exc=http.client.IncompleteRead(b"abc", 2)),
              (None, "IncompleteRead: IncompleteRead(3 bytes read, 2 more expected)")),
             ("fetch InvalidURL", _opener(http.client.InvalidURL("bad")), (None, "InvalidURL: bad"))]
    for name, op, want in reads:
        try:
            got = fetch("o/r", "main", "p", opener=op)
        except Exception as e:  # a raise is a FAIL, never a crash of the selftest
            got = ("raised", f"{type(e).__name__}: {e}")
        bad += got != want
        print(f"  {'PASS' if got == want else 'FAIL'}  {name}: {got!r}")
    sent = {}

    def ua_op(req, timeout):  # records what the request carries; the value itself is never printed
        sent["ua"] = req.get_header("User-agent")
        return _Resp(b"x")
    try:
        fetch("o/r", "main", "p", opener=ua_op)
    except Exception:  # a raise is a FAIL, never a crash of the selftest
        pass
    ua_ok = re.fullmatch(UA_RULE, sent.get("ua") or "") is not None
    bad += not ua_ok
    print(f"  {'PASS' if ua_ok else 'FAIL'}  fetch sends a User-Agent of the form name/ver (support address): "
          f"{'yes' if ua_ok else 'no'}")
    total = len(cases) + len(reads) + 1
    print(f"SELFTEST {'PASSED' if not bad else 'FAILED'} ({total - bad} of {total})")
    return 1 if bad else 0


def main():
    if "--selftest" in sys.argv:
        return selftest()
    ref = "main"
    if "--main-ref" in sys.argv:
        i = sys.argv.index("--main-ref") + 1
        if i >= len(sys.argv):
            print("usage: check_vendored_scan.py [--selftest] [--main-ref REF] -- nothing compared")
            return 2
        ref = sys.argv[i]
    src = json.load(open(os.path.join(ROOT, "scan_image.SOURCE.json")))
    local = open(os.path.join(ROOT, "scan_image.py"), "rb").read()
    at_commit, why_commit = fetch(src["repo"], src["commit"], src["path"])
    at_main, why_main = fetch(src["repo"], ref, src["path"])
    code, lines = verdict(local, at_commit, at_main, why_commit, why_main)
    print("\n".join(lines))
    print({0: "RESULT: OK", 1: "RESULT: DIFFERS (exit 1)",
           2: "RESULT: CANNOT OBSERVE (exit 2) -- a read failed; this is not a pass"}[code])
    return code


if __name__ == "__main__":
    sys.exit(main())
