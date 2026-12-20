import hashlib
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ctrl import download


BLOB = b"0123456789abcdef" * 4096
SHA = hashlib.sha256(BLOB).hexdigest()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    honour_range = True
    requests = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != "/model.gguf":
            self.send_error(404)
            return
        range_header = self.headers.get("Range")
        self.__class__.requests.append(range_header)
        start = 0
        if range_header and range_header.startswith("bytes=") and self.honour_range:
            start = int(range_header[len("bytes="):].split("-")[0])
            if start >= len(BLOB):
                self.send_response(416)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            chunk = BLOB[start:]
            self.send_response(206)
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, len(BLOB) - 1, len(BLOB)))
        else:
            chunk = BLOB
            self.send_response(200)
        self.send_header("Content-Length", str(len(chunk)))
        self.end_headers()
        self.wfile.write(chunk)


class DownloadTests(unittest.TestCase):
    def setUp(self):
        _Handler.requests = []
        _Handler.honour_range = True
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:%d/model.gguf" % self.port
        self.tmp = tempfile.TemporaryDirectory()
        self.dest = os.path.join(self.tmp.name, "model.gguf")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_fresh_download_verifies_hash_and_size(self):
        seen = []
        result = download.download(self.url, self.dest, sha256=SHA, size=len(BLOB),
                                   progress=lambda d, t: seen.append((d, t)))
        self.assertEqual(result["bytes"], len(BLOB))
        self.assertEqual(result["sha256"], SHA)
        self.assertEqual(open(self.dest, "rb").read(), BLOB)
        self.assertFalse(os.path.exists(self.dest + ".part"))
        self.assertTrue(seen)
        self.assertEqual(seen[-1], (len(BLOB), len(BLOB)))

    def test_existing_matching_file_is_not_downloaded_again(self):
        download.download(self.url, self.dest, sha256=SHA)
        _Handler.requests = []
        result = download.download(self.url, self.dest, sha256=SHA)
        self.assertEqual(result["bytes"], len(BLOB))
        self.assertEqual(_Handler.requests, [])

    def test_resumes_from_part_when_server_honours_range(self):
        with open(self.dest + ".part", "wb") as fh:
            fh.write(BLOB[:1000])
        result = download.download(self.url, self.dest, sha256=SHA)
        self.assertEqual(result["bytes"], len(BLOB))
        self.assertEqual(_Handler.requests, ["bytes=1000-"])
        self.assertEqual(open(self.dest, "rb").read(), BLOB)

    def test_restarts_when_server_ignores_range(self):
        _Handler.honour_range = False
        with open(self.dest + ".part", "wb") as fh:
            fh.write(BLOB[:1000])
        result = download.download(self.url, self.dest, sha256=SHA)
        self.assertEqual(result["bytes"], len(BLOB))
        self.assertEqual(open(self.dest, "rb").read(), BLOB)

    def test_sha_mismatch_fails_and_leaves_no_model(self):
        with self.assertRaises(download.DownloadError):
            download.download(self.url, self.dest, sha256="0" * 64)
        self.assertFalse(os.path.exists(self.dest))
        self.assertFalse(os.path.exists(self.dest + ".part"))

    def test_size_mismatch_fails(self):
        with self.assertRaises(download.DownloadError):
            download.download(self.url, self.dest, size=len(BLOB) - 1)
        self.assertFalse(os.path.exists(self.dest))

    def test_bad_url_and_http_error(self):
        with self.assertRaises(download.DownloadError):
            download.download("ftp://example/model.gguf", self.dest)
        with self.assertRaises(download.DownloadError):
            download.download(self.url.replace("/model.gguf", "/missing"), self.dest)


if __name__ == "__main__":
    unittest.main()
