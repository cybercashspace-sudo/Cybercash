#!/usr/bin/env bash
set -euo pipefail

if [ -z "${JAVA_HOME:-}" ]; then
  if [ -d /usr/lib/jvm/java-17-openjdk-amd64 ]; then
    export JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64
  elif [ -d /usr/lib/jvm/temurin-17-jdk-amd64 ]; then
    export JAVA_HOME=/usr/lib/jvm/temurin-17-jdk-amd64
  fi
  if [ -z "${JAVA_HOME:-}" ]; then
    echo "JAVA_HOME is not set and no JDK 17 install was found." >&2
    exit 1
  fi
fi
export PATH="$JAVA_HOME/bin:$PATH"
java -version
export PIP_DISABLE_PIP_VERSION_CHECK="${PIP_DISABLE_PIP_VERSION_CHECK:-1}"

stage_dir="ci_android_src"
artifact_dir="bin"
app_src_dir="$stage_dir"

rm -rf "$stage_dir"
mkdir -p "$stage_dir" "$artifact_dir"

copy_paths=(
  buildozer.spec
  app.py
  kivy_app.py
  main.py
  app_config.json
  api
  assets
  android_src
  android_res
  components
  core
  features
  models
  runtime_database_guard.py
  runtime_money_guard.py
  screens
  services
  storage.py
  sitecustomize.py
  widgets.py
  theme
  theme.py
  utils
)

for path in "${copy_paths[@]}"; do
  if [ -e "$path" ]; then
    rsync -a \
      --exclude '__pycache__/' \
      --exclude '*.pyc' \
      --exclude 'test_*.py' \
      --exclude '*_test.py' \
      "$path" "$app_src_dir/"
  fi
done

if [ ! -s "$app_src_dir/android_res/values/firebase.xml" ]; then
  echo "Staged Android Firebase resources are missing. Validate Firebase config before building." >&2
  exit 1
fi

# Trim backend-only helpers from the Android staging tree.
rm -f \
  "$app_src_dir/screens/virtual_card.py" \
  "$app_src_dir/screens/statement_service.py" \
  "$app_src_dir/utils/security.py"

if [ ! -f "$app_src_dir/main.py" ]; then
  if [ -f "$app_src_dir/kivy_app.py" ]; then
    echo "Auto-generating main.py shim for kivy_app.py..."
    cat <<EOF > "$app_src_dir/main.py"
from kivy_app import CyberCashApp
if __name__ == "__main__":
    CyberCashApp().run()
EOF
  else
    echo "Staged Android source is missing main.py and no kivy_app.py found to shim." >&2
    exit 1
  fi
fi

if [ ! -f "$app_src_dir/kivy_app.py" ]; then
  echo "Staged Android source is missing kivy_app.py" >&2
  find "$app_src_dir" -maxdepth 2 -type f | sort >&2
  exit 1
fi

python3 - <<'PY'
from pathlib import Path

spec_path = Path("ci_android_src") / "buildozer.spec"
text = spec_path.read_text(encoding="utf-8")
updated = []
replaced = False
for line in text.splitlines():
    if line.startswith("source.dir ="):
        updated.append("source.dir = .")
        replaced = True
    else:
        updated.append(line)
if not replaced:
    raise SystemExit("buildozer.spec missing source.dir")
spec_path.write_text("\n".join(updated) + "\n", encoding="utf-8")
PY

echo "Staged Android app source:"
find "$app_src_dir" -maxdepth 2 -type f | sort | head -n 60
echo "Staged Android entrypoint files:"
ls -l "$app_src_dir/main.py" "$app_src_dir/app.py" "$app_src_dir/kivy_app.py"

python3 -m venv .ci-buildozer-venv
source .ci-buildozer-venv/bin/activate

python -m pip install --upgrade pip "setuptools<70.0.0" wheel
python -m pip install cython==0.29.37 # Pinning to a known stable version
python -m pip install buildozer==1.5.0 # Ensure buildozer itself is installed

git config --global http.version HTTP/1.1 || true
git config --global http.lowSpeedLimit 0 || true
git config --global http.lowSpeedTime 999999 || true
git config --global http.postBuffer 524288000 || true

pushd "$stage_dir" >/dev/null

p4a_parent_dir=".buildozer/android/platform"
p4a_dir="$p4a_parent_dir/python-for-android"
private_app_dir=".buildozer/android/app"
mkdir -p "$p4a_parent_dir"

p4a_ref="${P4A_REF:-$(python3 - <<'PY'
from configparser import ConfigParser
from pathlib import Path

spec = ConfigParser()
spec.read(Path("buildozer.spec"), encoding="utf-8")
for section in ("app", "p4a"):
    if spec.has_option(section, "p4a.branch"):
        print(spec.get(section, "p4a.branch"))
        break
else:
    print("master")
PY
)}"
echo "Using python-for-android ref: $p4a_ref"

p4a_needs_clone=1
if git -C "$p4a_dir" rev-parse --is-inside-work-tree >/dev/null 2>&1 && \
   git -C "$p4a_dir" rev-parse --verify HEAD >/dev/null 2>&1; then
  current_p4a_ref="$(git -C "$p4a_dir" describe --tags --exact-match HEAD 2>/dev/null || git -C "$p4a_dir" rev-parse --verify HEAD)"
  if [ "$current_p4a_ref" = "$p4a_ref" ]; then
    p4a_needs_clone=0
  else
    echo "Cached python-for-android ref is $current_p4a_ref; expected $p4a_ref. Refreshing..."
  fi
fi

if [ "$p4a_needs_clone" -eq 1 ]; then
  rm -rf "$p4a_dir"
  echo "Pre-cloning python-for-android ($p4a_ref) with retries..."
  for attempt in 1 2 3 4 5; do
    echo "python-for-android clone attempt $attempt/5"
    if git clone --depth 1 --single-branch --branch "$p4a_ref" https://github.com/kivy/python-for-android.git "$p4a_dir"; then
      git config --global --add safe.directory "$(pwd)/$p4a_dir" || true
      git -C "$p4a_dir" describe --tags --exact-match HEAD || git -C "$p4a_dir" rev-parse --short HEAD
      break
    fi
    rm -rf "$p4a_dir"
    if [ "$attempt" -eq 5 ]; then
      echo "Failed to pre-clone python-for-android after multiple attempts." >&2
      exit 1
    fi
    sleep $((attempt * 10))
  done
fi

git config --global --add safe.directory "$(pwd)/$p4a_dir" || true

# Normalize the checkout to a real local branch so Buildozer keeps the patched recipe.
git -C "$p4a_dir" checkout -B "$p4a_ref"


patch_firebase_gradle_compatibility() {
  python3 - "$p4a_dir" <<'PY'
from pathlib import Path
import sys

root = Path(sys.argv[1])
template = root / "pythonforandroid" / "bootstraps" / "common" / "build" / "templates" / "build.tmpl.gradle"
wrapper = root / "pythonforandroid" / "bootstraps" / "common" / "build" / "gradle" / "wrapper" / "gradle-wrapper.properties"

source = template.read_text(encoding="utf-8")
old_agp = "        classpath 'com.android.tools.build:gradle:8.1.1'"
new_agp = "        classpath 'com.android.tools.build:gradle:8.4.2'"
legacy_kotlin = "        classpath 'org.jetbrains.kotlin:kotlin-gradle-plugin:1.9.22'"

if new_agp not in source:
    if old_agp not in source:
        raise SystemExit("Pinned p4a Android Gradle Plugin line changed; refusing an unsafe patch.")
    source = source.replace(old_agp, new_agp, 1)
if legacy_kotlin in source:
    source = source.replace(legacy_kotlin + "\n", "", 1)
template.write_text(source, encoding="utf-8")

wrapper_text = wrapper.read_text(encoding="utf-8")
url_lines = [line for line in wrapper_text.splitlines() if line.startswith("distributionUrl=")]
if len(url_lines) != 1:
    raise SystemExit("Pinned p4a Gradle wrapper has an unexpected distributionUrl.")
old_url = "gradle-8.0.2-all.zip"
new_url = "gradle-8.6-all.zip"
if new_url not in url_lines[0]:
    if old_url not in url_lines[0]:
        raise SystemExit("Pinned p4a Gradle wrapper version changed; refusing an unsafe patch.")
    wrapper_text = wrapper_text.replace(old_url, new_url, 1)
    wrapper.write_text(wrapper_text, encoding="utf-8")

if new_agp not in template.read_text(encoding="utf-8"):
    raise SystemExit("Android Gradle Plugin update did not persist.")
if new_url not in wrapper.read_text(encoding="utf-8"):
    raise SystemExit("Gradle wrapper update did not persist.")
print("Configured Android Gradle Plugin 8.4.2 with Gradle 8.6 for Firebase DataStore.")
PY
}

patch_firebase_gradle_compatibility

# Discard only the generated app distribution so the patched Gradle template
# is rendered even when GitHub restores an older Buildozer cache.
arch_suffix="$(python3 - <<'PY'
from configparser import ConfigParser
from pathlib import Path

spec = ConfigParser()
spec.read(Path("buildozer.spec"), encoding="utf-8")
archs = spec.get("app", "android.archs", fallback="")
values = [value.strip() for value in archs.split(",") if value.strip()]
if not values:
    raise SystemExit("buildozer.spec is missing android.archs")
print("_".join(values))
PY
)"
cached_dist="$p4a_parent_dir/build-$arch_suffix/dists/cybercash"
case "$cached_dist" in
  "$p4a_parent_dir"/build-*/dists/cybercash)
    if [ -d "$cached_dist" ]; then
      echo "Removing stale generated Android distribution to apply the patched Gradle template."
      rm -rf "$cached_dist"
    fi
    ;;
  *)
    echo "Refusing to remove unexpected Buildozer distribution path: $cached_dist" >&2
    exit 1
    ;;
esac

patch_sdl2_image_recipe() {
  python3 - "$p4a_dir" <<'PY'
from pathlib import Path
import sys

recipe = Path(sys.argv[1]) / "pythonforandroid" / "recipes" / "sdl2_image" / "__init__.py"
lines = recipe.read_text(encoding="utf-8").splitlines()
updated = []
skip_prebuild = False

for line in lines:
    if line.strip() == "patches = ['enable-webp.patch']":
        updated.append("    patches = []")
        continue

    if line.startswith("    def prebuild_arch(self, arch):"):
        updated.extend(
            [
                "    def prebuild_arch(self, arch):",
                "        # WebP is disabled to avoid the optional external download step.",
                "        super().prebuild_arch(arch)",
                "",
            ]
        )
        skip_prebuild = True
        continue

    if skip_prebuild:
        if line.startswith("recipe = LibSDL2Image()"):
            skip_prebuild = False
            updated.append(line)
        continue

    updated.append(line)

recipe.write_text("\n".join(updated) + "\n", encoding="utf-8")
PY
}

patch_sdl2_image_recipe

patch_freetype_recipe() {
  python3 - "$p4a_dir" <<'PY'
from pathlib import Path
import sys

recipe = Path(sys.argv[1]) / "pythonforandroid" / "recipes" / "freetype" / "__init__.py"
source = recipe.read_text(encoding="utf-8")
savannah_url = "https://download.savannah.gnu.org/releases/freetype/freetype-{version}.tar.gz"
mirror_url = "https://downloads.sourceforge.net/project/freetype/freetype2/{version}/freetype-{version}.tar.gz"

if mirror_url in source:
    print("FreeType recipe already uses the SourceForge mirror.")
elif savannah_url in source:
    recipe.write_text(source.replace(savannah_url, mirror_url, 1), encoding="utf-8")
    print("Patched FreeType recipe to use the SourceForge mirror.")
else:
    raise SystemExit("Could not safely patch the pinned FreeType recipe URL.")
PY
}

patch_freetype_recipe

seed_private_app_dir() {
  rm -rf "$private_app_dir"
  mkdir -p "$private_app_dir"
  rsync -a --delete \
    --exclude '.buildozer/' \
    --exclude 'bin/' \
    --exclude '__pycache__/' \
    --exclude '*.pyc' \
    ./ "$private_app_dir/"
  if [ ! -f "$private_app_dir/main.py" ]; then
    echo "Private Android app dir is missing main.py after seeding." >&2
    find "$private_app_dir" -maxdepth 2 -type f | sort >&2
    exit 1
  fi
  echo "Seeded Android private app entrypoint:"
  ls -l "$private_app_dir/main.py" "$private_app_dir/app.py" "$private_app_dir/kivy_app.py"
}

seed_private_app_dir

build_log="${GITHUB_WORKSPACE:-$(pwd)}/buildozer.log"
build_mode="${ANDROID_BUILD_MODE:-debug}"
case "$build_mode" in
  debug|release) ;;
  *) echo "Unsupported ANDROID_BUILD_MODE: $build_mode (expected debug or release)." >&2; exit 2 ;;
esac
if ! buildozer -v android "$build_mode" >"$build_log" 2>&1; then
  # Buildozer prints the full runner environment on failure. Redact values before
  # the log is uploaded or printed so CI diagnostics cannot expose credentials.
  python3 - "$build_log" <<'PY'
from pathlib import Path
import re
import sys

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8", errors="replace")
text = re.sub(
    r"(?m)^([^\n]*#\s+[A-Z][A-Z0-9_]*\s*=\s*).*$",
    r"\1'[REDACTED]'",
    text,
)
path.write_text(text, encoding="utf-8")
PY
  echo "Buildozer failure diagnostics (sanitized):" >&2
  grep -Ein "error|failed|traceback|exception|fatal|undefined reference|no such file|killed|not found|cannot|could not|unsupported|permission denied|exit code" "$build_log" | tail -n 120 >&2 || true
  echo "Buildozer final log lines (sanitized):" >&2
  tail -n 100 "$build_log" >&2
  echo "Buildozer failed; private app dir contents:" >&2
  find "$private_app_dir" -maxdepth 2 -type f | sort | head -n 120 >&2 || true
  exit 1
fi
popd >/dev/null

shopt -s nullglob
artifacts=("$stage_dir"/bin/*.apk "$stage_dir"/bin/*.aab)

if [ "${#artifacts[@]}" -eq 0 ]; then
  echo "Build completed, but no APK or AAB was found in $stage_dir/bin" >&2
  exit 1
fi

# Firebase Installations references this AndroidX DataStore class. Fail the
# release build if D8/R8 leaves it out of DEX.
for artifact in "${artifacts[@]}"; do
  case "$artifact" in
    *.apk)
      dex_entries="$(unzip -Z1 "$artifact" | grep -E '^classes([0-9]+)?\.dex$' || true)"
      if [ -z "$dex_entries" ]; then
        echo "Release APK contains no DEX files: $artifact" >&2
        exit 1
      fi
      datastore_class_found=0
      while IFS= read -r dex_entry; do
        if unzip -p "$artifact" "$dex_entry" | strings -a | grep -F 'androidx/datastore/preferences/PreferenceDataStoreDelegateKt' >/dev/null; then
          datastore_class_found=1
          break
        fi
      done <<< "$dex_entries"
      if [ "$datastore_class_found" -ne 1 ]; then
        echo "::error::Release APK is missing PreferenceDataStoreDelegateKt from DEX. Verify the explicit AndroidX DataStore artifact and shrinker rules." >&2
        exit 1
      fi
      echo "Verified Firebase AndroidX DataStore delegate is packaged in DEX."
      ;;
    *.aab)
      echo "Skipping APK DEX class check for Android App Bundle: $artifact"
      ;;
  esac
done
python3 - "${artifacts[@]}" <<'PY'
import io
import sys
import tarfile
import zipfile


def has_module(names, module_name):
    # private.tar stores package paths with slashes (screens/login.py).
    path_module = module_name.replace(".", "/")
    suffixes = (f"{module_name}.py", f"{module_name}.pyc", f"{path_module}.py", f"{path_module}.pyc")
    return any(name.endswith(suffixes) for name in names)


failures = []
for artifact in sys.argv[1:]:
    try:
        with zipfile.ZipFile(artifact) as apk:
            private_tar = apk.read("assets/private.tar")
        with tarfile.open(fileobj=io.BytesIO(private_tar)) as archive:
            names = set(archive.getnames())
    except Exception as exc:
        failures.append(f"{artifact}: unable to inspect assets/private.tar: {exc}")
        continue

    required_modules = ("main", "kivy_app", "screens.login", "screens.register", "screens.otp", "screens.reset_pin")
    missing = [module for module in required_modules if not has_module(names, module)]
    if missing:
        failures.append(f"{artifact}: missing Android app module(s): {', '.join(missing)}")
        continue

    required_layouts = ("screens/login.kv", "screens/register.kv")
    missing_layouts = [layout for layout in required_layouts if not any(name.endswith(layout) for name in names)]
    if missing_layouts:
        failures.append(f"{artifact}: missing auth layout(s): {', '.join(missing_layouts)}")
        continue

    print(f"Verified auth app modules and layouts in {artifact}: {', '.join(required_modules)}, {', '.join(required_layouts)}")

if failures:
    print("Android artifact validation failed:", file=sys.stderr)
    for failure in failures:
        print(f" - {failure}", file=sys.stderr)
    sys.exit(1)
PY

cp -f "${artifacts[@]}" "$artifact_dir/"
echo "Android artifacts copied to $artifact_dir:"
for artifact in "${artifacts[@]}"; do
  echo " - $artifact_dir/$(basename "$artifact")"
done
