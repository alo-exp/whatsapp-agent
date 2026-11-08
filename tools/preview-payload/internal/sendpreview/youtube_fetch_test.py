"""Synthetic socket/DNS responses only: this suite never uses the network."""
import importlib.util
import io
import pathlib
import socket
import ssl
import struct
import time
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location("youtube_fetch", pathlib.Path(__file__).with_name("youtube_fetch.py"))
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)
VIDEO = "Synthetic01"


class SyntheticTLS:
    def __init__(self, response=b"", error=None):
        self.response = bytearray(response)
        self.sent = []
        self.timeouts = []
        self.closed = False
        self.error = error

    def settimeout(self, value):
        self.timeouts.append(value)

    def recv_into(self, target):
        if self.error:
            raise self.error
        count = min(len(target), len(self.response))
        target[:count] = self.response[:count]
        del self.response[:count]
        return count

    def sendall(self, data):
        self.sent.append(data)

    def close(self):
        self.closed = True


def synthetic_response(body=b"SYNTHETIC", status="200 OK", mime="application/json", extra=""):
    return ("HTTP/1.1 %s\r\nContent-Type: %s\r\n%s\r\n" % (status, mime, extra)).encode("ascii") + body


class HelperTests(unittest.TestCase):
    def test_public_address_policy(self):
        for address in ("8.8.8.8", "142.250.191.206", "2606:4700:4700::1111"):
            with self.subTest(address=address):
                self.assertTrue(helper.public_ip(address), "public address rejected")
        for address in ("10.0.0.1", "172.16.0.1", "192.168.1.1", "127.0.0.1", "0.1.2.3", "100.64.1.1", "169.254.169.254", "192.0.0.9", "192.0.2.1", "198.18.0.1", "198.51.100.1", "203.0.113.1", "224.0.0.1", "240.0.0.1", "255.255.255.255", "::", "::1", "::ffff:8.8.8.8", "64:ff9b::808:808", "64:ff9b:1::1", "100::1", "2001::1", "2001:2::1", "2001:db8::1", "2002:808:808::1", "fc00::1", "fec0::1", "fe80::1", "ff02::1", "8.8.8.8%eth0", "not-an-ip"):
            with self.subTest(address=address):
                self.assertFalse(helper.public_ip(address), "private/reserved/transition address accepted")

    def test_actual_tls_context_requires_verified_tls12(self):
        context = helper._tls_context()
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertGreaterEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)

    def test_dns_mixed_response_pins_only_public_literal_once(self):
        answers = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 443)) for ip in ("127.0.0.1", "142.250.191.206")]
        raw = mock.Mock()
        tls = SyntheticTLS()
        context = mock.Mock()
        context.wrap_socket.return_value = tls
        with mock.patch.object(socket, "getaddrinfo", return_value=answers) as resolve, mock.patch.object(socket, "socket", return_value=raw), mock.patch.object(helper, "_tls_context", return_value=context):
            try:
                result = helper._connect("www.youtube.com", time.monotonic() + 2)
            except Exception as error:
                self.fail("fixed-host public pinned connection unavailable: %s" % type(error).__name__)
        self.assertIs(result, tls)
        self.assertEqual(resolve.call_count, 1, "DNS was repeated, allowing rebinding")
        raw.connect.assert_called_once_with(("142.250.191.206", 443))
        context.wrap_socket.assert_called_once_with(raw, server_hostname="www.youtube.com")

    def test_private_only_and_unknown_host_do_not_connect(self):
        answers = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", 443))]
        with mock.patch.object(socket, "getaddrinfo", return_value=answers), mock.patch.object(socket, "socket") as create:
            with self.assertRaises(Exception):
                helper._connect("www.youtube.com", time.monotonic() + 2)
            create.assert_not_called()
        with mock.patch.object(socket, "getaddrinfo") as resolve:
            with self.assertRaises(Exception):
                helper._connect("evil.test", time.monotonic() + 2)
            resolve.assert_not_called()

    def test_certificate_failure_closes_owned_socket(self):
        answers = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("142.250.191.206", 443))]
        raw, context = mock.Mock(), mock.Mock()
        context.wrap_socket.side_effect = ssl.SSLCertVerificationError("SYNTHETIC certificate invalid")
        with mock.patch.object(socket, "getaddrinfo", return_value=answers), mock.patch.object(socket, "socket", return_value=raw), mock.patch.object(helper, "_tls_context", return_value=context):
            with self.assertRaises(ssl.SSLCertVerificationError):
                helper._connect("www.youtube.com", time.monotonic() + 2)
        raw.close.assert_called_once()

    def test_valid_fixed_resources_and_wire_request(self):
        for kind, mime, host, path in (("metadata", "application/json", "www.youtube.com", b"/oembed?"), ("thumbnail", "image/jpeg", "i.ytimg.com", ("/vi/" + VIDEO + "/hqdefault.jpg").encode())):
            with self.subTest(kind=kind):
                tls = SyntheticTLS(synthetic_response(mime=mime, extra="Content-Length: 9\r\n"))
                with mock.patch.object(helper, "_connect", return_value=tls) as connect:
                    try:
                        body = helper._fetch_resource(VIDEO, kind, time.monotonic() + 2)
                    except Exception as error:
                        self.fail("fixed bounded resource failed: %s" % type(error).__name__)
                self.assertEqual(body, b"SYNTHETIC")
                self.assertEqual(connect.call_args.args[0], host)
                self.assertIn(b"GET " + path, tls.sent[0])
                self.assertIn(("\r\nHost: " + host + "\r\n").encode(), tls.sent[0])
                self.assertTrue(tls.closed)
                self.assertTrue(tls.timeouts and all(0 < n <= 2 for n in tls.timeouts))

    def test_http_negative_boundaries(self):
        cases = {
            "redirect": synthetic_response(status="302 Found", extra="Location: https://127.0.0.1/\r\n"),
            "status": synthetic_response(status="404 Not Found"),
            "mime": synthetic_response(mime="text/html"),
            "missing_mime": b"HTTP/1.1 200 OK\r\n\r\nSYNTHETIC",
            "duplicate_mime": synthetic_response(extra="Content-Type: application/json\r\n"),
            "duplicate_length": synthetic_response(extra="Content-Length: 9\r\nContent-Length: 9\r\n"),
            "invalid_length": synthetic_response(extra="Content-Length: +9\r\n"),
            "length_and_chunked": synthetic_response(extra="Content-Length: 9\r\nTransfer-Encoding: chunked\r\n"),
            "truncated_length": synthetic_response(extra="Content-Length: 10\r\n"),
            "oversized_declared": synthetic_response(extra="Content-Length: 65537\r\n"),
            "oversized_streamed": synthetic_response(body=b"a" * 65537),
            "encoded_body": synthetic_response(extra="Content-Encoding: gzip\r\n"),
            "oversized_headers": synthetic_response(extra="X-Large: " + "a" * 65537 + "\r\n"),
            "chunk_truncated": synthetic_response(body=b"9\r\nSHORT", extra="Transfer-Encoding: chunked\r\n"),
        }
        for name, response in cases.items():
            with self.subTest(name=name):
                tls = SyntheticTLS(response)
                with mock.patch.object(helper, "_connect", return_value=tls) as connect:
                    with self.assertRaises(Exception):
                        helper._fetch_resource(VIDEO, "metadata", time.monotonic() + 2)
                    self.assertEqual(connect.call_count, 1, "redirect or HTTP retry followed")
                self.assertTrue(tls.closed)

    def test_thumbnail_size_and_truncation_boundaries(self):
        cases = {
            "oversized_declared": synthetic_response(mime="image/jpeg", extra="Content-Length: 307201\r\n"),
            "oversized_streamed": synthetic_response(mime="image/jpeg", body=b"x" * 307201),
            "truncated_length": synthetic_response(mime="image/jpeg", extra="Content-Length: 10\r\n"),
        }
        for name, response in cases.items():
            with self.subTest(name=name):
                tls = SyntheticTLS(response)
                with mock.patch.object(helper, "_connect", return_value=tls):
                    with self.assertRaises(Exception):
                        helper._fetch_resource(VIDEO, "thumbnail", time.monotonic() + 2)
                self.assertTrue(tls.closed)

    def test_read_timeout_closes_socket(self):
        tls = SyntheticTLS(error=socket.timeout("SYNTHETIC timeout"))
        with mock.patch.object(helper, "_connect", return_value=tls):
            with self.assertRaises(socket.timeout):
                helper._fetch_resource(VIDEO, "metadata", time.monotonic() + 2)
        self.assertTrue(tls.closed)

    def test_invalid_id_budget_and_kind_never_connect(self):
        with mock.patch.object(helper, "_connect") as connect:
            for video_id, budget in (("../anything", 2), (VIDEO + "\n", 2), (VIDEO, 0), (VIDEO, 11), (VIDEO, float("nan")), (VIDEO, float("inf"))):
                with self.subTest(video_id=video_id, budget=budget), self.assertRaises(Exception):
                    helper.fetch_resources(video_id, budget)
            with self.assertRaises(Exception):
                helper._fetch_resource(VIDEO, "arbitrary", time.monotonic() + 2)
            connect.assert_not_called()

    def test_shared_budget_and_raw_bytes_preserved(self):
        raw_json, raw_jpeg = b'{"title":"SYNTHETIC","title":"duplicate"}', b"SYNTHETIC raw jpeg"
        with mock.patch.object(helper, "_fetch_resource", side_effect=[raw_json, raw_jpeg]) as fetch:
            metadata, jpeg = helper.fetch_resources(VIDEO, 2)
        self.assertEqual((metadata, jpeg), (raw_json, raw_jpeg))
        self.assertEqual([c.args[1] for c in fetch.call_args_list], ["metadata", "thumbnail"])
        self.assertEqual(fetch.call_args_list[0].args[2], fetch.call_args_list[1].args[2])

    def test_expired_dns_result_never_opens_socket(self):
        answers = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("142.250.191.206", 443))]
        with mock.patch.object(socket, "getaddrinfo", return_value=answers), mock.patch.object(socket, "socket") as create, mock.patch.object(helper.time, "monotonic", side_effect=[0, 2]):
            with self.assertRaises(TimeoutError):
                helper._connect("www.youtube.com", 1)
            create.assert_not_called()

    def test_header_trickle_uses_absolute_read_deadline(self):
        tls = SyntheticTLS(b"HTTP/1.1 200 OK\r\n")
        original_read = tls.recv_into
        def one_byte(target):
            return original_read(memoryview(target)[:1])
        tls.recv_into = one_byte
        with mock.patch.object(helper, "_connect", return_value=tls), mock.patch.object(helper.time, "monotonic", side_effect=[0, 0, 0, 2]):
            with self.assertRaises(TimeoutError):
                helper._fetch_resource(VIDEO, "metadata", 1)
        self.assertTrue(tls.closed)

    def test_main_protocol_preserves_raw_untrusted_bytes(self):
        metadata, jpeg = b'{"title":"duplicate","title":"duplicate"}', b"SYNTHETIC jpeg\xff"
        stdout = mock.Mock()
        stdout.buffer = io.BytesIO()
        with mock.patch.object(helper.sys, "argv", ["embedded", VIDEO, "2"]), mock.patch.object(helper.sys, "stdout", stdout), mock.patch.object(helper, "fetch_resources", return_value=(metadata, jpeg)):
            helper.main()
        self.assertEqual(stdout.buffer.getvalue(), struct.pack(">II", len(metadata), len(jpeg)) + metadata + jpeg)
        with mock.patch.object(helper.sys, "argv", ["embedded", VIDEO, "2", "https://evil.test/"]), mock.patch.object(helper, "fetch_resources") as fetch:
            with self.assertRaises(Exception):
                helper.main()
            fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
