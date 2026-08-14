#!/usr/bin/env python3
"""Keep a Hikvision device on the required NTP/time-zone settings.

Designed for GitHub Actions, but it can also be run locally.
The device password is intentionally read from HIK_PASSWORD so it is not
published in this public repository.
"""

from __future__ import annotations

import os
import sys
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Optional

import requests
from requests.auth import HTTPDigestAuth


DEVICE_URL = os.getenv("HIK_DEVICE_URL", "http://217.29.138.128:4373").rstrip("/")
USERNAME = os.getenv("HIK_USERNAME", "admin")
PASSWORD = os.getenv("HIK_PASSWORD", "")

# Settings shown in the Hikvision web interface.
EXPECTED_TIME_MODE = "NTP"
EXPECTED_TIME_ZONE = os.getenv("HIK_TIME_ZONE", "CST-3:00:00")  # POSIX UTC+03:00
EXPECTED_NTP_SERVER = os.getenv("HIK_NTP_SERVER", "51.145.123.29")
EXPECTED_NTP_PORT = int(os.getenv("HIK_NTP_PORT", "123"))
EXPECTED_NTP_INTERVAL = int(os.getenv("HIK_NTP_INTERVAL", "60"))

TIME_ENDPOINT = "/ISAPI/System/time"
NTP_ITEM_ENDPOINTS = (
    "/ISAPI/System/time/ntpServers/1",
    "/ISAPI/System/time/ntpServers",
)

TIMEOUT = 20


def local_name(tag: str) -> str:
    return tag.split("}", 1)[-1]


def find_first(root: ET.Element, name: str) -> Optional[ET.Element]:
    for element in root.iter():
        if local_name(element.tag) == name:
            return element
    return None


def child_by_name(root: ET.Element, name: str) -> Optional[ET.Element]:
    for child in list(root):
        if local_name(child.tag) == name:
            return child
    return None


def namespace_from_tag(tag: str) -> str:
    if tag.startswith("{") and "}" in tag:
        return tag[1:].split("}", 1)[0]
    return "http://www.isapi.org/ver20/XMLSchema"


def qname(ns: str, name: str) -> str:
    return f"{{{ns}}}{name}"


def get_text(root: ET.Element, name: str) -> Optional[str]:
    element = find_first(root, name)
    if element is None or element.text is None:
        return None
    return element.text.strip()


def set_text(root: ET.Element, name: str, value: str) -> bool:
    element = find_first(root, name)
    if element is None:
        return False
    element.text = value
    return True


def xml_bytes(root: ET.Element) -> bytes:
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


class HikvisionTimeKeeper:
    def __init__(self) -> None:
        if not PASSWORD:
            raise RuntimeError(
                "HIK_PASSWORD is not set. Add it as a GitHub Actions secret "
                "or export it before running locally."
            )

        self.session = requests.Session()
        self.session.auth = HTTPDigestAuth(USERNAME, PASSWORD)
        self.session.headers.update({"Accept": "application/xml"})

    def request(self, method: str, endpoint: str, data: bytes | None = None) -> requests.Response:
        url = f"{DEVICE_URL}{endpoint}"
        headers = {"Content-Type": "application/xml"} if data is not None else None
        response = self.session.request(
            method,
            url,
            data=data,
            headers=headers,
            timeout=TIMEOUT,
        )
        return response

    def get_xml(self, endpoint: str) -> tuple[requests.Response, Optional[ET.Element]]:
        response = self.request("GET", endpoint)
        if not response.ok:
            return response, None
        try:
            return response, ET.fromstring(response.content)
        except ET.ParseError as exc:
            raise RuntimeError(f"Invalid XML from {endpoint}: {exc}") from exc

    def put_xml(self, endpoint: str, root: ET.Element) -> None:
        response = self.request("PUT", endpoint, xml_bytes(root))
        if not response.ok:
            raise RuntimeError(
                f"PUT {endpoint} failed: HTTP {response.status_code}: {response.text[:1000]}"
            )

        # Hikvision can return HTTP 200 with a ResponseStatus XML body.
        try:
            status_root = ET.fromstring(response.content)
            status_code = get_text(status_root, "statusCode")
            if status_code and status_code not in {"0", "1"}:
                raise RuntimeError(
                    f"PUT {endpoint} rejected by device: {response.text[:1000]}"
                )
        except ET.ParseError:
            pass

    def enforce_time_mode_and_zone(self) -> bool:
        response, root = self.get_xml(TIME_ENDPOINT)
        if root is None:
            raise RuntimeError(
                f"GET {TIME_ENDPOINT} failed: HTTP {response.status_code}: {response.text[:1000]}"
            )

        current_mode = get_text(root, "timeMode")
        current_zone = get_text(root, "timeZone")
        current_local_time = get_text(root, "localTime")

        print("Device time configuration:")
        print(f"  Local time : {current_local_time or 'unknown'}")
        print(f"  Time mode  : {current_mode or 'unknown'}")
        print(f"  Time zone  : {current_zone or 'unknown'}")

        changed = False
        if current_mode != EXPECTED_TIME_MODE:
            if not set_text(root, "timeMode", EXPECTED_TIME_MODE):
                ns = namespace_from_tag(root.tag)
                ET.SubElement(root, qname(ns, "timeMode")).text = EXPECTED_TIME_MODE
            changed = True

        if current_zone != EXPECTED_TIME_ZONE:
            if not set_text(root, "timeZone", EXPECTED_TIME_ZONE):
                ns = namespace_from_tag(root.tag)
                ET.SubElement(root, qname(ns, "timeZone")).text = EXPECTED_TIME_ZONE
            changed = True

        if changed:
            print("Correcting time mode/time zone...")
            self.put_xml(TIME_ENDPOINT, root)
        else:
            print("Time mode and time zone are already correct.")

        return changed

    def _patch_ntp_server(self, root: ET.Element) -> tuple[ET.Element, bool]:
        # Some devices return NTPServer directly; others return NTPServerList.
        server = root if local_name(root.tag) == "NTPServer" else find_first(root, "NTPServer")
        if server is None:
            raise RuntimeError("Device returned NTP XML without an NTPServer node.")

        ns = namespace_from_tag(server.tag)
        changed = False

        def ensure(name: str, value: str) -> None:
            nonlocal changed
            element = child_by_name(server, name)
            if element is None:
                element = ET.SubElement(server, qname(ns, name))
                element.text = value
                changed = True
            elif (element.text or "").strip() != value:
                element.text = value
                changed = True

        # Prefer IP addressing because the configured NTP server is an IP.
        ensure("addressingFormat", "ipaddress")

        ip_element = child_by_name(server, "ipAddress")
        host_element = child_by_name(server, "hostName")
        if ip_element is not None:
            if (ip_element.text or "").strip() != EXPECTED_NTP_SERVER:
                ip_element.text = EXPECTED_NTP_SERVER
                changed = True
        elif host_element is not None:
            # Some firmware uses hostName even when the value is an IPv4 address.
            if (host_element.text or "").strip() != EXPECTED_NTP_SERVER:
                host_element.text = EXPECTED_NTP_SERVER
                changed = True
        else:
            ET.SubElement(server, qname(ns, "ipAddress")).text = EXPECTED_NTP_SERVER
            changed = True

        ensure("portNo", str(EXPECTED_NTP_PORT))

        interval = child_by_name(server, "synchronizeInterval")
        if interval is None:
            interval = child_by_name(server, "interval")
        if interval is None:
            ET.SubElement(server, qname(ns, "synchronizeInterval")).text = str(EXPECTED_NTP_INTERVAL)
            changed = True
        elif (interval.text or "").strip() != str(EXPECTED_NTP_INTERVAL):
            interval.text = str(EXPECTED_NTP_INTERVAL)
            changed = True

        return server, changed

    def enforce_ntp_server(self) -> bool:
        last_error = None

        for endpoint in NTP_ITEM_ENDPOINTS:
            response, root = self.get_xml(endpoint)
            if root is None:
                last_error = f"HTTP {response.status_code}: {response.text[:500]}"
                continue

            print(f"NTP configuration endpoint: {endpoint}")
            server, changed = self._patch_ntp_server(root)

            print(f"  NTP server : {get_text(server, 'ipAddress') or get_text(server, 'hostName') or 'unknown'}")
            print(f"  NTP port   : {get_text(server, 'portNo') or 'unknown'}")
            print(
                "  Interval   : "
                f"{get_text(server, 'synchronizeInterval') or get_text(server, 'interval') or 'unknown'} min"
            )

            if not changed:
                print("NTP server settings are already correct.")
                return False

            print("Correcting NTP server settings...")

            # If this is a list response, PUT only the NTPServer item to /1.
            put_endpoint = endpoint
            put_root = root
            if local_name(root.tag) != "NTPServer":
                put_endpoint = "/ISAPI/System/time/ntpServers/1"
                put_root = server

            self.put_xml(put_endpoint, put_root)
            return True

        raise RuntimeError(
            "Could not read an NTP configuration endpoint. Last response: "
            + (last_error or "unknown error")
        )

    def verify(self) -> None:
        print("\nVerifying final device settings...")
        response, root = self.get_xml(TIME_ENDPOINT)
        if root is None:
            raise RuntimeError(f"Verification GET failed: HTTP {response.status_code}")

        mode = get_text(root, "timeMode")
        zone = get_text(root, "timeZone")
        if mode != EXPECTED_TIME_MODE or zone != EXPECTED_TIME_ZONE:
            raise RuntimeError(
                f"Verification failed: timeMode={mode!r}, timeZone={zone!r}"
            )

        print("Verification passed.")


def main() -> int:
    print("Hikvision Device Time Checker")
    print(f"Device      : {DEVICE_URL}")
    print(f"Username    : {USERNAME}")
    print("Password    : [hidden]")
    print(f"Required TZ : GMT+03:00 ({EXPECTED_TIME_ZONE})")
    print(f"Required NTP: {EXPECTED_NTP_SERVER}:{EXPECTED_NTP_PORT}")
    print(f"Interval    : {EXPECTED_NTP_INTERVAL} min")
    print(f"Run time    : {datetime.now().astimezone().isoformat(timespec='seconds')}")
    print("-" * 60)

    try:
        keeper = HikvisionTimeKeeper()
        time_changed = keeper.enforce_time_mode_and_zone()
        ntp_changed = keeper.enforce_ntp_server()
        keeper.verify()

        if time_changed or ntp_changed:
            print("\nRESULT: Device configuration was corrected successfully.")
        else:
            print("\nRESULT: Device configuration already matched the required settings.")
        return 0
    except requests.RequestException as exc:
        print(f"\nNETWORK ERROR: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
