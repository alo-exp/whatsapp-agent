"""Private, fixed-resource YouTube helper; embedded by the Go payload pilot."""

import http.client
import io
import ipaddress
import math
import re
import socket
import ssl
import struct
import sys
import time

MAX_JSON = 64 << 10
MAX_JPEG = 300 << 10
HOSTS = frozenset(("www.youtube.com", "i.ytimg.com"))
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}", re.ASCII)
# Mirror upstream safePreviewIP's explicit policy, with mapped IPv6 rejected
# rather than unmapped. ipaddress's non-global checks may be stricter by version.
BLOCKED = tuple(ipaddress.ip_network(prefix) for prefix in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
    "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
    "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24",
    "224.0.0.0/4", "240.0.0.0/4", "255.255.255.255/32", "::/96",
    "::1/128", "::ffff:0:0/96", "64:ff9b::/96", "64:ff9b:1::/48",
    "100::/64", "2001::/23", "2001:2::/48", "2001:db8::/32", "2002::/16",
    "fc00::/7", "fec0::/10", "fe80::/10", "ff00::/8",
))
# Bound HTTP parser header allocations as well as the wire/body below.
http.client._MAXLINE = 8192
http.client._MAXHEADERS = 64


class FetchError(Exception):
    pass


def public_ip(text):
    if "%" in text:
        return False
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    return (address.is_global and not address.is_private and
            not address.is_loopback and not address.is_link_local and
            not address.is_multicast and not address.is_unspecified and
            not address.is_reserved and
            not any(address in prefix for prefix in BLOCKED))


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("provider deadline exceeded")
    return remaining


def _tls_context():
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.check_hostname = True
    return context


def _connect(host, deadline):
    if host not in HOSTS:
        raise FetchError("unapproved provider host")
    _remaining(deadline)
    # Resolve once, then connect literal public addresses only. No library can
    # re-resolve or implicitly retry a hostname. Go's context bounds DNS too.
    answers = socket.getaddrinfo(host, 443, socket.AF_UNSPEC,
                                 socket.SOCK_STREAM, socket.IPPROTO_TCP)
    candidates, seen = [], set()
    for family, socktype, protocol, _, sockaddr in answers:
        if family not in (socket.AF_INET, socket.AF_INET6) or socktype != socket.SOCK_STREAM:
            continue
        address = sockaddr[0]
        if not public_ip(address) or (family, address) in seen:
            continue
        seen.add((family, address))
        candidates.append((family, address))
    if not candidates:
        raise FetchError("provider resolves to a private or local address")
    candidates.sort(key=lambda candidate: candidate[0] != socket.AF_INET)
    context = _tls_context()
    for family, address in candidates:
        _remaining(deadline)
        raw = socket.socket(family, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        try:
            raw.settimeout(min(2.0, _remaining(deadline)))
            target = (address, 443) if family == socket.AF_INET else (address, 443, 0, 0)
            raw.connect(target)
            raw.settimeout(_remaining(deadline))
            return context.wrap_socket(raw, server_hostname=host)
        except ssl.SSLCertVerificationError:
            raw.close()
            raise
        except OSError:
            raw.close()
    raise FetchError("provider connection failed")


class _DeadlineReader(io.RawIOBase):
    def __init__(self, sock, deadline, wire_limit):
        super().__init__()
        self.sock, self.deadline, self.remaining_wire = sock, deadline, wire_limit

    def readable(self):
        return True

    def readinto(self, target):
        if self.remaining_wire <= 0:
            raise FetchError("provider wire response too large")
        self.sock.settimeout(_remaining(self.deadline))
        count = self.sock.recv_into(memoryview(target)[:min(len(target), self.remaining_wire)])
        self.remaining_wire -= count
        return count


class _ResponseSocket:
    def __init__(self, sock, deadline, limit):
        self.sock, self.deadline, self.limit = sock, deadline, limit

    def makefile(self, mode):
        return io.BufferedReader(_DeadlineReader(self.sock, self.deadline, self.limit))


def _resource(video_id, kind):
    if not isinstance(video_id, str) or not VIDEO_ID.fullmatch(video_id):
        raise FetchError("invalid video identity")
    if kind == "metadata":
        return ("www.youtube.com", "/oembed?url=https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3D" + video_id + "&format=json", "application/json", MAX_JSON)
    if kind == "thumbnail":
        return ("i.ytimg.com", "/vi/" + video_id + "/hqdefault.jpg", "image/jpeg", MAX_JPEG)
    raise FetchError("invalid provider resource")


def _single_header(response, name, required=False):
    values = response.headers.get_all(name, [])
    if len(values) > 1 or (required and len(values) != 1):
        raise FetchError("invalid provider response headers")
    return values[0] if values else None


def _fetch_resource(video_id, kind, deadline):
    host, path, mime, limit = _resource(video_id, kind)
    sock = _connect(host, deadline)
    response = None
    try:
        sock.settimeout(_remaining(deadline))
        request = ("GET %s HTTP/1.1\r\nHost: %s\r\nUser-Agent: wacli\r\nAccept: %s\r\nAccept-Encoding: identity\r\nConnection: close\r\n\r\n" % (path, host, mime)).encode("ascii")
        sock.sendall(request)
        response = http.client.HTTPResponse(_ResponseSocket(sock, deadline, limit + (64 << 10)))
        response.begin()
        # No redirect handler or automatic HTTP retry exists in this path.
        if response.status != 200:
            raise FetchError("provider HTTP status rejected")
        content_type = _single_header(response, "Content-Type", required=True)
        # Accept the provider's optional charset parameter, never comma lists.
        if not re.fullmatch(re.escape(mime) + r'(?:\s*;\s*charset=(?:utf-8|"utf-8"))?', content_type, re.IGNORECASE):
            raise FetchError("provider Content-Type rejected")
        content_length = _single_header(response, "Content-Length")
        transfer_encoding = _single_header(response, "Transfer-Encoding")
        content_encoding = _single_header(response, "Content-Encoding")
        if content_encoding is not None and content_encoding.lower() != "identity":
            raise FetchError("provider Content-Encoding rejected")
        if transfer_encoding is not None and (transfer_encoding.lower() != "chunked" or content_length is not None):
            raise FetchError("provider Transfer-Encoding rejected")
        expected = None
        if content_length is not None:
            if not re.fullmatch(r"[0-9]{1,12}", content_length, re.ASCII):
                raise FetchError("provider Content-Length rejected")
            expected = int(content_length)
            if expected > limit:
                raise FetchError("provider body too large")
        chunks, count = [], 0
        while True:
            sock.settimeout(_remaining(deadline))
            chunk = response.read1(min(16384, limit + 1 - count))
            if not chunk:
                break
            chunks.append(chunk)
            count += len(chunk)
            if count > limit:
                raise FetchError("provider body too large")
        if expected is not None and count != expected:
            raise FetchError("provider response truncated")
        _remaining(deadline)
        return b"".join(chunks)
    finally:
        if response is not None:
            response.close()
        sock.close()


def fetch_resources(video_id, budget):
    _resource(video_id, "metadata")
    if not math.isfinite(budget) or budget <= 0 or budget > 10:
        raise FetchError("invalid provider budget")
    deadline = time.monotonic() + budget
    metadata = _fetch_resource(video_id, "metadata", deadline)
    thumbnail = _fetch_resource(video_id, "thumbnail", deadline)
    return metadata, thumbnail


def main():
    if len(sys.argv) != 3:
        raise FetchError("invalid helper arguments")
    metadata, thumbnail = fetch_resources(sys.argv[1], float(sys.argv[2]))
    sys.stdout.buffer.write(struct.pack(">II", len(metadata), len(thumbnail)))
    sys.stdout.buffer.write(metadata)
    sys.stdout.buffer.write(thumbnail)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Never disclose headers, environment, URLs, addresses or provider data.
        sys.stderr.write("YouTube provider fetch failed\n")
        sys.exit(1)
