#!/usr/bin/env python3
"""A tiny HTTP server for the fetch tests: ranges, and a log of what was asked.

The real fetcher talks to Hugging Face or a mirror; asking it to download a
multi-gigabyte model in a test is not an option, and a mirror is not a dependency a
test may have. This server serves one file from memory and answers Range requests
the way a CDN does, so the parts loop, the resume path and the checksum check are
exercised for real.

    rangeserver.py FILE PORT LOGFILE [--no-range] [--no-etag]

--no-range mimics the mirrors that ignore Range and answer 200 with the whole
body: cadger must detect that and refuse to stitch the bytes together.
--no-etag mimics a source that publishes no content hash (no ETag header), so the
fetch has nothing to verify against and must say so rather than abort.
Each request appends one line to LOGFILE: "<range header or '-'><TAB><status>".
"""
import http.server
import hashlib
import socketserver
import sys
import threading

path, port, logfile = sys.argv[1], int(sys.argv[2]), sys.argv[3]
NO_RANGE = "--no-range" in sys.argv[4:]
NO_ETAG = "--no-etag" in sys.argv[4:]
with open(path, "rb") as fh:
    BODY = fh.read()


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass                                   # the log file is the only output

    def _log(self, range_header, status):
        with open(logfile, "a", encoding="utf-8") as fh:
            fh.write("%s\t%s\n" % (range_header or "-", status))

    def do_HEAD(self):
        self._log(self.headers.get("Range"), 200)
        self.send_response(200)
        self.send_header("Content-Length", str(len(BODY)))
        if not NO_ETAG:
            # The REAL content hash, as Hugging Face publishes it: the LFS object id
            # IS the file's sha256. A dummy value made the "verify against the
            # source's own hash" path untestable - the fetch would compare against a
            # hash that could never match.
            self.send_header("ETag", '"%s"' % hashlib.sha256(BODY).hexdigest())
        self.end_headers()

    def do_GET(self):
        rng = self.headers.get("Range")
        if rng and not NO_RANGE:
            start_s, end_s = rng.replace("bytes=", "").split("-", 1)
            start = int(start_s)
            end = int(end_s) if end_s else len(BODY) - 1
            chunk = BODY[start:end + 1]
            self._log(rng, 206)
            self.send_response(206)
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, start + len(chunk) - 1, len(BODY)))
            self.send_header("Content-Length", str(len(chunk)))
            self.end_headers()
            self.wfile.write(chunk)
            return
        self._log(rng, 200)
        self.send_response(200)
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


with Server(("127.0.0.1", port), Handler) as httpd:
    print("ready", flush=True)
    httpd.serve_forever()
