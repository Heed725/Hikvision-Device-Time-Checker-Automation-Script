#!/usr/bin/env python3
"""Keep a Hikvision device on the required NTP/time-zone settings.

Designed for GitHub Actions, but it can also be run locally.
The script first reads the current settings. If they already match the
required values it makes no changes. It only sends PUT requests when a
setting is actually different.
"""

from __future__ import annotations

import os
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Optional

import requests
from requests.auth import HTTPDigestAuth


DEVICE_URL = os.getenv("HIK_DEVICE_URL", "http://217.29.138.128:4373").rstrip("/")
USERNAME = os.getenv("HIK_USERNAME", "admin")
PASSWORD = os.getenv("HIK_PASSWORD", "Bahdela01")

EXPECTED_TIME_MODE = "NTP"
EXPECTED_TIME_ZONE = os.getenv("HIK_TIME_ZONE", "CST-3:00:00")
EXPECTED_NTP_SERVER = os.getenv("HIK_NTP_SERVER", "51.145.123.29")
EXPECTED_NTP_PORT = str(os.getenv("HIK_NTP_PORT", "123"))
EXPECTED_NTP_INTERVAL = str(os.getenv("HIK_NTP_INTERVAL", "60"))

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
    # Hikvision firmware may report "MessageParametersLack: timeMode" when
    # ElementTree emits <ns0:Time>. Register the device namespace as the
    # default so the payload is serialized as <Time xmlns="...">.
    namespace = namespace_from_tag(root.tag)
    ET.register_namespace("", namespace)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


class HikvisionTimeKeeper:
    def __init__(self) -> None:
        self.session = requests.Session()
        self.session.auth = HTTPDigestAuth(USERNAME, PASSWORD)
        self.session.headers.update({"Accept": "application/xml"})

    def request(
        self, method: str, endpoint: str, data: bytes | None = None
    ) -> requests.Response:
        url = f"{DEVICE_URL}{endpoint}"
        headers = {"Content-Type": "application/xml"} if data is not None else None
        return self.session.request(
            method, url, data=data, headers=headers, timeout=TIMEOUT
        )

    def get_xml(
        self, endpoint: str
    ) -> tuple[requests.Response, Optional[ET.Element]]:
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
                f"PUT {endpoint} failed: HTTP {response.status_code}: "
                f"{response.text[:1000]}"
            )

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
                f"GET {TIME_ENDPOINT} failed: HTTP {response.status_code}: "
                f"{response.text[:1000]}"
            )

        current_mode = get_text(root, "timeMode")
        current_zone = get_text(root, "timeZone")
        current_local_time = get_text(root, "localTime")

        print("Device time configuration:")
        print(f"  Local time : {current_local_time or 'unknown'}")
        print(f"  Time mode  : {current_mode or 'unknown'}")
        print(f"  Time zone  : {current_zone or 'unknown'}")

        mode_ok = (current_mode or "").strip().upper() == EXPECTED_TIME_MODE
        zone_ok = current_zone == EXPECTED_TIME_ZONE

        if mode_ok and zone_ok:
            print("Time mode and time zone are already correct. Leaving unchanged.")
            return False

        if not mode_ok:
            if not set_text(root, "timeMode", EXPECTED_TIME_MODE):
                ns = namespace_from_tag(root.tag)
                ET.SubElement(root, qname(ns, "timeMode")).text = EXPECTED_TIME_MODE

        if not zone_ok:
            if not set_text(root, "timeZone", EXPECTED_TIME_ZONE):
                ns = namespace_from_tag(root.tag)
                ET.SubElement(root, qname(ns, "timeZone")).text = EXPECTED_TIME_ZONE

        if not mode_ok:
            print(
                f"AUTO-REPAIR: time mode is {current_mode or 'unknown'}; "
                f"switching it to {EXPECTED_TIME_MODE}."
            )
        if not zone_ok:
            print(
                f"AUTO-REPAIR: time zone is {current_zone or 'unknown'}; "
                f"switching it to {EXPECTED_TIME_ZONE}."
            )

        print("Time mode/time zone differs from required values. Correcting...")
        try:
            self.put_xml(TIME_ENDPOINT, root)
        except RuntimeError as full_payload_error:
            # Some Hikvision firmware returns read-only fields in GET /time and then
            # rejects that same full document on PUT. Retry with only writable fields.
            print(
                "Full time document was rejected; retrying with a minimal "
                "Hikvision Time payload."
            )
            ns = namespace_from_tag(root.tag)
            minimal_root = ET.Element(root.tag, root.attrib)
            ET.SubElement(minimal_root, qname(ns, "timeMode")).text = (
                EXPECTED_TIME_MODE
            )
            if current_local_time:
                ET.SubElement(minimal_root, qname(ns, "localTime")).text = (
                    current_local_time
                )
            ET.SubElement(minimal_root, qname(ns, "timeZone")).text = (
                EXPECTED_TIME_ZONE
            )
            try:
                self.put_xml(TIME_ENDPOINT, minimal_root)
            except RuntimeError as minimal_payload_error:
                raise RuntimeError(
                    "Could not switch the device from "
                    f"{current_mode or 'unknown'} to {EXPECTED_TIME_MODE}. "
                    f"Full payload error: {full_payload_error}; "
                    f"minimal payload error: {minimal_payload_error}"
                ) from minimal_payload_error

        # Give the device a moment to apply NTP mode, then confirm this repair
        # immediately instead of waiting until the end of the run.
        for attempt in range(1, 4):
            if attempt > 1:
                time.sleep(2)
            verify_response, verify_root = self.get_xml(TIME_ENDPOINT)
            if verify_root is None:
                print(
                    f"AUTO-REPAIR verification attempt {attempt}/3 failed: "
                    f"HTTP {verify_response.status_code}"
                )
                continue
            repaired_mode = get_text(verify_root, "timeMode")
            repaired_zone = get_text(verify_root, "timeZone")
            if (
                (repaired_mode or "").strip().upper() == EXPECTED_TIME_MODE
                and repaired_zone == EXPECTED_TIME_ZONE
            ):
                print(
                    "AUTO-REPAIR confirmed: device time mode is NTP and "
                    "the time zone is correct."
                )
                return True
            print(
                f"AUTO-REPAIR verification attempt {attempt}/3: "
                f"timeMode={repaired_mode!r}, timeZone={repaired_zone!r}"
            )

        raise RuntimeError(
            "The device accepted the time update but did not remain in NTP mode "
            "after three verification attempts."
        )

    def read_ntp_values(
        self, root: ET.Element
    ) -> tuple[ET.Element, Optional[str], Optional[str], Optional[str]]:
        server = (
            root
            if local_name(root.tag) == "NTPServer"
            else find_first(root, "NTPServer")
        )
        if server is None:
            raise RuntimeError("Device returned NTP XML without an NTPServer node.")

        current_server = get_text(server, "ipAddress") or get_text(server, "hostName")
        current_port = get_text(server, "portNo")
        current_interval = get_text(server, "synchronizeInterval") or get_text(
            server, "interval"
        )
        return server, current_server, current_port, current_interval

    def patch_existing_ntp_fields(self, server: ET.Element) -> None:
        """Change only fields already returned by this firmware.

        This avoids adding optional XML nodes that some Hikvision firmware rejects
        with HTTP 400 / Invalid Content.
        """
        ip_element = child_by_name(server, "ipAddress")
        host_element = child_by_name(server, "hostName")
        port_element = child_by_name(server, "portNo")
        interval_element = child_by_name(server, "synchronizeInterval")
        if interval_element is None:
            interval_element = child_by_name(server, "interval")

        if ip_element is not None:
            ip_element.text = EXPECTED_NTP_SERVER
        elif host_element is not None:
            host_element.text = EXPECTED_NTP_SERVER
        else:
            raise RuntimeError(
                "NTP server differs, but this firmware did not return an editable "
                "ipAddress or hostName field."
            )

        if port_element is None:
            raise RuntimeError(
                "NTP port differs, but this firmware did not return an editable portNo field."
            )
        port_element.text = EXPECTED_NTP_PORT

        if interval_element is None:
            raise RuntimeError(
                "NTP interval differs, but this firmware did not return an editable "
                "interval field."
            )
        interval_element.text = EXPECTED_NTP_INTERVAL

    def enforce_ntp_server(self) -> bool:
        last_error = None

        for endpoint in NTP_ITEM_ENDPOINTS:
            response, root = self.get_xml(endpoint)
            if root is None:
                last_error = f"HTTP {response.status_code}: {response.text[:500]}"
                continue

            server, current_server, current_port, current_interval = self.read_ntp_values(
                root
            )

            print(f"NTP configuration endpoint: {endpoint}")
            print(f"  NTP server : {current_server or 'unknown'}")
            print(f"  NTP port   : {current_port or 'unknown'}")
            print(f"  Interval   : {current_interval or 'unknown'} min")

            server_ok = current_server == EXPECTED_NTP_SERVER
            port_ok = current_port == EXPECTED_NTP_PORT
            interval_ok = current_interval == EXPECTED_NTP_INTERVAL

            if server_ok and port_ok and interval_ok:
                print("NTP server settings are already correct. Leaving unchanged.")
                return False

            print("NTP settings differ from required values:")
            if not server_ok:
                print(
                    f"  Server: {current_server or 'unknown'} -> {EXPECTED_NTP_SERVER}"
                )
            if not port_ok:
                print(f"  Port: {current_port or 'unknown'} -> {EXPECTED_NTP_PORT}")
            if not interval_ok:
                print(
                    f"  Interval: {current_interval or 'unknown'} -> "
                    f"{EXPECTED_NTP_INTERVAL} min"
                )

            self.patch_existing_ntp_fields(server)

            put_endpoint = endpoint
            put_root = root
            if local_name(root.tag) != "NTPServer":
                put_endpoint = "/ISAPI/System/time/ntpServers/1"
                put_root = server

            print("Correcting NTP settings...")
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

        ntp_verified = False
        last_error = None
        for endpoint in NTP_ITEM_ENDPOINTS:
            ntp_response, ntp_root = self.get_xml(endpoint)
            if ntp_root is None:
                last_error = (
                    f"HTTP {ntp_response.status_code}: {ntp_response.text[:500]}"
                )
                continue

            _, server, port, interval = self.read_ntp_values(ntp_root)
            if (
                server != EXPECTED_NTP_SERVER
                or port != EXPECTED_NTP_PORT
                or interval != EXPECTED_NTP_INTERVAL
            ):
                raise RuntimeError(
                    "NTP verification failed: "
                    f"server={server!r}, port={port!r}, interval={interval!r}"
                )
            ntp_verified = True
            break

        if not ntp_verified:
            raise RuntimeError(
                "Could not verify NTP settings. Last response: "
                + (last_error or "unknown error")
            )

        print("Verification passed: all required time settings are correct.")


def main() -> int:
    print("Hikvision Device Time Checker")
    print(f"Device      : {DEVICE_URL}")
    print(f"Username    : {USERNAME}")
    print("Password    : [configured]")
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
            print("\nRESULT: Incorrect settings were found and corrected successfully.")
        else:
            print("\nRESULT: All settings were already correct. No changes were made.")
        return 0
    except requests.RequestException as exc:
        print(f"\nNETWORK ERROR: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
