#!/usr/bin/env python3
"""Fail Android APK validation unless Firebase's DataStore class is defined in DEX."""
from __future__ import annotations

import struct
import sys
import zipfile

TARGET = "Landroidx/datastore/preferences/PreferenceDataStoreDelegateKt;"


def read_u32(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 4 > len(data):
        raise ValueError("DEX table header is outside the file")
    return struct.unpack_from("<I", data, offset)[0]


def read_uleb128(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    shift = 0
    for _ in range(5):
        if offset >= len(data):
            raise ValueError("DEX string length is truncated")
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, offset
        shift += 7
    raise ValueError("DEX string length is invalid")


def class_descriptors(dex: bytes) -> set[str]:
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

    def string_at(index: int) -> str:
        if index >= string_count:
            raise ValueError("DEX string index is outside the table")
        data_off = read_u32(dex, string_off + index * 4)
        _, start = read_uleb128(dex, data_off)
        end = dex.find(b"\0", start)
        if end < 0:
            raise ValueError("DEX string is not terminated")
        return dex[start:end].decode("ascii")

    types = [read_u32(dex, type_off + i * 4) for i in range(type_count)]
    defined = set()
    for i in range(class_count):
        descriptor_index = read_u32(dex, class_off + i * 32)
        if descriptor_index >= len(types):
            raise ValueError("DEX class descriptor index is invalid")
        defined.add(string_at(types[descriptor_index]))
    return defined


def apk_defines(apk_path: str) -> bool:
    with zipfile.ZipFile(apk_path) as archive:
        dex_names = sorted(
            name for name in archive.namelist()
            if name == "classes.dex"
            or (name.startswith("classes") and name.endswith(".dex"))
        )
        if not dex_names:
            raise ValueError("APK contains no DEX files")
        return any(TARGET in class_descriptors(archive.read(name)) for name in dex_names)


def main(paths: list[str]) -> int:
    if not paths:
        print("Usage: verify_android_dex_class.py APK [APK ...]", file=sys.stderr)
        return 2
    failures = []
    for path in paths:
        try:
            if apk_defines(path):
                print(f"Verified Firebase DataStore class definition in {path}")
            else:
                failures.append(f"{path}: required class is referenced or absent, not defined")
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
