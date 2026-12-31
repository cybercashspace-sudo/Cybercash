#!/usr/bin/env python3
"""Validate Firebase messaging classes and unresolved DataStore references in APK DEX."""
from __future__ import annotations

import struct
import sys
import zipfile

DATASTORE_TYPE = b"Landroidx/datastore/preferences/PreferenceDataStoreDelegateKt;"
REQUIRED_FCM_TYPES = {
    b"Lcom/google/firebase/messaging/FirebaseMessaging;",
    b"Lcom/google/firebase/messaging/FirebaseMessagingService;",
}


def read_u32(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 4 > len(data):
        raise ValueError("DEX table header is outside the file")
    return struct.unpack_from("<I", data, offset)[0]


def read_uleb128(data: bytes, offset: int) -> int:
    value = 0
    shift = 0
    for _ in range(5):
        if offset >= len(data):
            raise ValueError("DEX string length is truncated")
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value
        shift += 7
    raise ValueError("DEX string length is invalid")


def read_dex_types(dex: bytes) -> tuple[set[bytes], set[bytes]]:
    if len(dex) < 112 or not dex.startswith(b"dex\n"):
        raise ValueError("invalid or truncated DEX file")
    if read_u32(dex, 36) != 112:
        raise ValueError("unsupported DEX header size")

    string_count, string_off = struct.unpack_from("<II", dex, 56)
    type_count, type_off = struct.unpack_from("<II", dex, 64)
    class_count, class_off = struct.unpack_from("<II", dex, 96)
    if string_off + string_count * 4 > len(dex):
        raise ValueError("DEX string table is outside the file")
    if type_off + type_count * 4 > len(dex):
        raise ValueError("DEX type table is outside the file")
    if class_off + class_count * 32 > len(dex):
        raise ValueError("DEX class table is outside the file")

    strings: dict[int, bytes] = {}

    def string_at(index: int) -> bytes:
        if index >= string_count:
            raise ValueError("DEX string index is outside the table")
        if index not in strings:
            data_off = read_u32(dex, string_off + index * 4)
            # DEX string_data_item starts with a UTF-16 length encoded as ULEB128.
            # Skip that prefix, then read modified UTF-8 through its NUL terminator.
            prefix = data_off
            for _ in range(5):
                if prefix >= len(dex):
                    raise ValueError("DEX string length is truncated")
                current = dex[prefix]
                prefix += 1
                if current < 0x80:
                    break
            else:
                raise ValueError("DEX string length is invalid")
            end = dex.find(b"\0", prefix)
            if end < 0:
                raise ValueError("DEX string is not terminated")
            strings[index] = dex[prefix:end]
        return strings[index]

    type_string_indexes = [
        read_u32(dex, type_off + i * 4) for i in range(type_count)
    ]
    types = [string_at(index) for index in type_string_indexes]
    defined = set()
    for i in range(class_count):
        descriptor_index = read_u32(dex, class_off + i * 32)
        if descriptor_index >= len(types):
            raise ValueError("DEX class descriptor index is invalid")
        defined.add(types[descriptor_index])
    return set(types), defined


def inspect_apk(path: str) -> tuple[set[bytes], set[bytes]]:
    referenced: set[bytes] = set()
    defined: set[bytes] = set()
    with zipfile.ZipFile(path) as archive:
        dex_names = sorted(
            name for name in archive.namelist()
            if name == "classes.dex"
            or (name.startswith("classes") and name.endswith(".dex"))
        )
        if not dex_names:
            raise ValueError("APK contains no DEX files")
        for name in dex_names:
            refs, defs = read_dex_types(archive.read(name))
            referenced.update(refs)
            defined.update(defs)
    return referenced, defined


def main(paths: list[str]) -> int:
    if not paths:
        print("Usage: verify_android_dex_class.py APK [APK ...]", file=sys.stderr)
        return 2
    failures = []
    for path in paths:
        try:
            referenced, defined = inspect_apk(path)
            missing_fcm = REQUIRED_FCM_TYPES - defined
            if missing_fcm:
                names = ", ".join(
                    item.decode("ascii") for item in sorted(missing_fcm)
                )
                failures.append(f"{path}: missing Firebase class definition(s): {names}")
            elif DATASTORE_TYPE in referenced and DATASTORE_TYPE not in defined:
                failures.append(
                    f"{path}: Firebase references DataStore but its class definition is missing"
                )
            else:
                print(f"Verified Firebase messaging classes and DataStore references in {path}")
        except (OSError, ValueError, zipfile.BadZipFile, struct.error) as exc:
            failures.append(f"{path}: unable to validate DEX: {exc}")
    if failures:
        print("Android DEX validation failed:", file=sys.stderr)
        for failure in failures:
            print(f" - {failure}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
