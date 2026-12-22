"""Tiny in-memory S3-compatible HTTP server for cloud sync tests."""

import hashlib
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse
from xml.sax.saxutils import escape


class FakeS3Server:
    def __init__(self, bucket: str = "test-bucket"):
        self.bucket = bucket
        self.objects: dict[str, bytes] = {}
        self.timestamps: dict[str, float] = {}
        self.requests: list[dict] = []
        self.multipart: dict[str, dict[int, bytes]] = {}
        self._upload_seq = 0
        self.lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "FakeS3/1.0"

            def log_message(self, fmt, *args):
                return

            def _parsed(self):
                parsed = urlparse(self.path)
                raw_path = unquote(parsed.path).lstrip("/")
                if "/" in raw_path:
                    bucket, key = raw_path.split("/", 1)
                else:
                    bucket, key = raw_path, ""
                query = parse_qs(parsed.query, keep_blank_values=True)
                return bucket, key, query

            def _record(self, method: str) -> bool:
                auth = self.headers.get("Authorization", "")
                with outer.lock:
                    outer.requests.append({
                        "method": method,
                        "path": self.path,
                        "auth": auth,
                    })
                if not auth.startswith("AWS4-HMAC-SHA256"):
                    self._xml_error(403, "AccessDenied", "Missing AWS signature")
                    return False
                return True

            def _xml_error(self, status: int, code: str, message: str) -> None:
                body = (
                    "<?xml version=\"1.0\" encoding=\"UTF-8\"?>"
                    f"<Error><Code>{code}</Code><Message>{escape(message)}</Message></Error>"
                ).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _bucket_key(self):
                return self._parsed()

            def do_PUT(self):
                if not self._record("PUT"):
                    return
                bucket, key, query = self._parsed()
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = self.rfile.read(length)
                if "uploadId" in query and "partNumber" in query:
                    upload_id = query["uploadId"][0]
                    part = int(query["partNumber"][0])
                    with outer.lock:
                        if upload_id not in outer.multipart:
                            self._xml_error(404, "NoSuchUpload", "Unknown upload")
                            return
                        outer.multipart[upload_id][part] = body
                    etag = hashlib.md5(body).hexdigest()
                    self.send_response(200)
                    self.send_header("ETag", f'"{etag}"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                with outer.lock:
                    outer.objects[key] = body
                    outer.timestamps[key] = time.time()
                etag = hashlib.md5(body).hexdigest()
                self.send_response(200)
                self.send_header("ETag", f'"{etag}"')
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_HEAD(self):
                if not self._record("HEAD"):
                    return
                _bucket, key, _query = self._parsed()
                with outer.lock:
                    exists = key in outer.objects
                    size = len(outer.objects.get(key, b""))
                    etag = hashlib.md5(outer.objects.get(key, b"")).hexdigest()
                if not exists:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("ETag", f'"{etag}"')
                self.send_header("Content-Length", str(size))
                self.send_header("Last-Modified", "Thu, 01 Jan 2026 00:00:00 GMT")
                self.end_headers()

            def do_DELETE(self):
                if not self._record("DELETE"):
                    return
                _bucket, key, query = self._parsed()
                if "uploadId" in query:
                    with outer.lock:
                        outer.multipart.pop(query["uploadId"][0], None)
                    self.send_response(204)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                with outer.lock:
                    outer.objects.pop(key, None)
                    outer.timestamps.pop(key, None)
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self):
                if not self._record("POST"):
                    return
                bucket, key, query = self._parsed()
                if "uploads" in query:
                    with outer.lock:
                        outer._upload_seq += 1
                        upload_id = f"upload-{outer._upload_seq}"
                        outer.multipart[upload_id] = {}
                    body = (
                        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>"
                        "<InitiateMultipartUploadResult "
                        "xmlns=\"http://s3.amazonaws.com/doc/2006-03-01/\">"
                        f"<Bucket>{escape(bucket or outer.bucket)}</Bucket>"
                        f"<Key>{escape(key)}</Key>"
                        f"<UploadId>{upload_id}</UploadId>"
                        "</InitiateMultipartUploadResult>"
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/xml")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if "uploadId" in query:
                    upload_id = query["uploadId"][0]
                    length = int(self.headers.get("Content-Length", "0") or "0")
                    body = self.rfile.read(length)
                    try:
                        root = ET.fromstring(body)
                        numbers = [
                            int(elem.text)
                            for elem in root.iter()
                            if elem.tag.split("}")[-1] == "PartNumber" and elem.text
                        ]
                    except (ET.ParseError, ValueError):
                        self._xml_error(400, "MalformedXML", "Invalid complete XML")
                        return
                    with outer.lock:
                        parts = outer.multipart.pop(upload_id, None)
                        if parts is None:
                            self._xml_error(404, "NoSuchUpload", "Unknown upload")
                            return
                        if not numbers or any(n not in parts for n in numbers):
                            self._xml_error(400, "InvalidPart", "Missing upload part")
                            return
                        combined = b"".join(parts[n] for n in sorted(numbers))
                        outer.objects[key] = combined
                        outer.timestamps[key] = time.time()
                    etag = hashlib.md5(combined).hexdigest()
                    xml = (
                        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>"
                        "<CompleteMultipartUploadResult "
                        "xmlns=\"http://s3.amazonaws.com/doc/2006-03-01/\">"
                        f"<Location>/{escape(bucket or outer.bucket)}/{escape(key)}</Location>"
                        f"<Bucket>{escape(bucket or outer.bucket)}</Bucket>"
                        f"<Key>{escape(key)}</Key>"
                        f"<ETag>&quot;{etag}&quot;</ETag>"
                        "</CompleteMultipartUploadResult>"
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/xml")
                    self.send_header("Content-Length", str(len(xml)))
                    self.end_headers()
                    self.wfile.write(xml)
                    return
                if "delete" not in query:
                    self._xml_error(501, "NotImplemented", "Unsupported POST")
                    return
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = self.rfile.read(length)
                deleted = []
                try:
                    root = ET.fromstring(body)
                    for elem in root.iter():
                        if elem.tag.split("}")[-1] == "Key" and elem.text:
                            with outer.lock:
                                outer.objects.pop(elem.text, None)
                                outer.timestamps.pop(elem.text, None)
                            deleted.append(elem.text)
                except ET.ParseError:
                    self._xml_error(400, "MalformedXML", "Invalid delete XML")
                    return
                parts = [
                    "<?xml version=\"1.0\" encoding=\"UTF-8\"?>",
                    "<DeleteResult xmlns=\"http://s3.amazonaws.com/doc/2006-03-01/\">",
                ]
                for obj_key in deleted:
                    parts.append(f"<Deleted><Key>{escape(obj_key)}</Key></Deleted>")
                parts.append("</DeleteResult>")
                xml_body = "".join(parts).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(xml_body)))
                self.end_headers()
                self.wfile.write(xml_body)

            def do_GET(self):
                if not self._record("GET"):
                    return
                bucket, key, query = self._parsed()
                if key and "list-type" not in query:
                    with outer.lock:
                        data = outer.objects.get(key)
                    if data is None:
                        self._xml_error(404, "NoSuchKey", f"No such key: {key}")
                        return
                    etag = hashlib.md5(data).hexdigest()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("ETag", f'"{etag}"')
                    self.send_header("Last-Modified", "Thu, 01 Jan 2026 00:00:00 GMT")
                    self.end_headers()
                    self.wfile.write(data)
                    return

                prefix = (query.get("prefix") or [""])[0]
                with outer.lock:
                    matching = sorted(k for k in outer.objects if k.startswith(prefix))
                    snapshot = [(k, outer.objects[k]) for k in matching]
                parts = [
                    "<?xml version=\"1.0\" encoding=\"UTF-8\"?>",
                    "<ListBucketResult xmlns=\"http://s3.amazonaws.com/doc/2006-03-01/\">",
                    f"<Name>{escape(bucket or outer.bucket)}</Name>",
                    f"<Prefix>{escape(prefix)}</Prefix>",
                    f"<KeyCount>{len(snapshot)}</KeyCount>",
                    "<MaxKeys>1000</MaxKeys>",
                    "<IsTruncated>false</IsTruncated>",
                ]
                for obj_key, data in snapshot:
                    etag = hashlib.md5(data).hexdigest()
                    with outer.lock:
                        ts = outer.timestamps.get(obj_key, time.time())
                    modified = datetime.fromtimestamp(ts, timezone.utc).strftime(
                        "%Y-%m-%dT%H:%M:%S.000Z"
                    )
                    parts.append(
                        "<Contents>"
                        f"<Key>{escape(obj_key)}</Key>"
                        f"<LastModified>{modified}</LastModified>"
                        f"<ETag>&quot;{etag}&quot;</ETag>"
                        f"<Size>{len(data)}</Size>"
                        "<StorageClass>STANDARD</StorageClass>"
                        "</Contents>"
                    )
                parts.append("</ListBucketResult>")
                body = "".join(parts).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def set_object_time(self, key: str, timestamp: float) -> None:
        """Set the LastModified time reported for one object (for lock tests)."""
        with self.lock:
            if key in self.timestamps:
                self.timestamps[key] = timestamp

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> "FakeS3Server":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
