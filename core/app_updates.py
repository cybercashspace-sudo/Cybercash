from __future__ import annotations

import webbrowser

from kivy.utils import platform


# Keep this fallback synchronized with buildozer.spec. Android reads the
# installed PackageInfo so users with older builds are compared accurately.
FALLBACK_VERSION_NAME = "1.0.2"
FALLBACK_BUILD_NUMBER = 2


def _version_key(value: str) -> tuple[int, ...]:
    """Normalize numeric release versions for reliable client-side comparison."""
    parts = []
    for item in str(value or "").strip().split("."):
        try:
            parts.append(int(item))
        except (TypeError, ValueError):
            return ()
    if not parts or len(parts) > 4:
        return ()
    return tuple((parts + [0, 0, 0, 0])[:4])


def release_is_newer(
    release_version: str,
    release_build_number: int,
    installed_version: str,
    installed_build_number: int,
) -> bool:
    """Defensively reject stale/equal server releases after a successful update."""
    release_key = _version_key(release_version)
    installed_key = _version_key(installed_version)
    if not release_key or not installed_key:
        return False
    try:
        release_build = max(0, int(release_build_number))
        installed_build = max(0, int(installed_build_number))
    except (TypeError, ValueError):
        return False
    return release_key > installed_key or (
        release_key == installed_key and release_build > installed_build
    )


def installed_app_version() -> tuple[str, int]:
    version_name = FALLBACK_VERSION_NAME
    build_number = FALLBACK_BUILD_NUMBER
    if platform != "android":
        return version_name, build_number

    try:
        from jnius import autoclass

        activity = autoclass("org.kivy.android.PythonActivity").mActivity
        package_name = str(activity.getPackageName())
        package_info = activity.getPackageManager().getPackageInfo(package_name, 0)
        version_name = str(package_info.versionName or version_name)
        try:
            build_number = int(package_info.longVersionCode or build_number)
        except Exception:
            build_number = int(package_info.versionCode or build_number)
    except Exception:
        # Update checking must never prevent a user from opening their wallet.
        pass
    return version_name, max(1, build_number)


def open_external_url(url: str) -> bool:
    """Open a release URL in Android's default browser, with a desktop fallback."""
    value = str(url or "").strip()
    if not value:
        return False
    if platform == "android":
        try:
            from jnius import autoclass

            activity = autoclass("org.kivy.android.PythonActivity").mActivity
            intent_class = autoclass("android.content.Intent")
            uri_class = autoclass("android.net.Uri")
            intent = intent_class(intent_class.ACTION_VIEW, uri_class.parse(value))
            activity.startActivity(intent)
            return True
        except Exception:
            pass
    try:
        return bool(webbrowser.open(value, new=2))
    except Exception:
        return False
