#!/usr/bin/env python3
"""Rebuild the OpenCode JavaScript bundle on device from pinned upstream source.

The verified Bionic native modules (OpenTUI, PTY and the parcel watcher) are
reused from the installed runtime, so this patcher only replaces the JavaScript
module graph. If upstream moves a native dependency pin, it refuses instead of
grafting incompatible libraries; --allow-native-reuse overrides that gate.

The new runtime is assembled beside the installed one, smoke-tested, and then
activated transactionally. A failed activation restores the previous runtime.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

UPSTREAM_REPO = "anomalyco/opencode"
UPSTREAM_GIT = f"https://github.com/{UPSTREAM_REPO}.git"
# Same metadata endpoint the installed launcher checks for updates.
RELEASE_METADATA_URL = "https://raw.githubusercontent.com/RC805700/opencode-termux/master/release-checksums.json"
RUNTIME_ID = "android-bionic-bun-v1"
SEMVER = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
TAG_REF = re.compile(r"refs/tags/(v2[.][0-9]+[.][0-9]+)")
SHA = re.compile(r"[0-9a-f]{40}")
MIN_FREE_BYTES = 512 * 1024 * 1024


def log(message: str) -> None:
    print(f"patch: {message}", flush=True)


def die(message: str) -> None:
    raise SystemExit(f"patch: {message}")


def run(cmd, *, cwd=None, env=None, capture=False, check=True):
    cmd = [str(part) for part in cmd]
    log("+ " + " ".join(cmd))
    result = subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )
    if check and result.returncode != 0:
        if capture:
            if result.stdout:
                sys.stderr.write(result.stdout)
            if result.stderr:
                sys.stderr.write(result.stderr)
        die(f"command failed with status {result.returncode}: {' '.join(cmd)}")
    return result


def fetch_json(url: str):
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "opencode-termux-patcher"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def read_marker(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def write_marker(path: Path, value: str) -> None:
    path.write_text(value + "\n", encoding="utf-8")
    path.chmod(0o600)


def semver_key(version: str) -> tuple[int, int, int]:
    if not SEMVER.fullmatch(version):
        die(f"invalid version: {version!r}")
    return tuple(int(part) for part in version.split("."))


def resolve_upstream(version: str | None, commit: str | None) -> tuple[str, str]:
    if commit:
        if not SHA.fullmatch(commit):
            die("--commit must be a 40-character git SHA")
        return version or "", commit
    payload = fetch_json(f"https://api.github.com/repos/{UPSTREAM_REPO}/git/matching-refs/tags/v2.")
    candidates = []
    for item in payload:
        match = TAG_REF.fullmatch(str(item.get("ref", "")))
        obj = item.get("object") or {}
        sha = obj.get("sha", "")
        if match and obj.get("type") == "commit" and SHA.fullmatch(sha):
            tag_version = match.group(1)[1:]
            candidates.append((semver_key(tag_version), tag_version, sha))
    if not candidates:
        die("no official OpenCode v2.x.y commit tags were found")
    _, latest_version, latest_sha = max(candidates)
    if version:
        for _, tag_version, sha in candidates:
            if tag_version == version:
                return version, sha
        die(f"upstream tag v{version} was not found")
    return latest_version, latest_sha


def checkout_source(work: Path, commit: str) -> Path:
    src = work / "opencode"
    if src.exists():
        if not (src / ".git").is_dir():
            die(f"working directory already exists and is not a checkout: {src}")
        run(["git", "-C", src, "fetch", "-q", "--depth=1", "origin", commit])
    else:
        src.mkdir(parents=True)
        run(["git", "-C", src, "init", "-q", "."])
        run(["git", "-C", src, "remote", "add", "origin", UPSTREAM_GIT])
        run(["git", "-C", src, "fetch", "-q", "--depth=1", "origin", commit])
    run(["git", "-C", src, "checkout", "-q", "-f", "--detach", "FETCH_HEAD"])
    head = run(["git", "-C", src, "rev-parse", "HEAD"], capture=True).stdout.strip()
    if head != commit:
        die(f"checked out {head}, expected {commit}")
    return src


def source_version(src: Path) -> str:
    for relative in ("package.json", "packages/opencode/package.json"):
        path = src / relative
        if not path.is_file():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        version = data.get("version")
        if isinstance(version, str) and SEMVER.fullmatch(version):
            return version
    die("upstream source has no supported package version")


def collect_pins(value, name: str, found: list[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key == name and isinstance(item, str):
                found.append(item)
            else:
                collect_pins(item, name, found)
    elif isinstance(value, list):
        for item in value:
            collect_pins(item, name, found)


def package_pin(src: Path, manifest: str, name: str) -> str:
    data = json.loads((src / manifest).read_text(encoding="utf-8"))
    found: list[str] = []
    collect_pins(data, name, found)
    # Workspace catalogs define the real version; dependency entries may only
    # say "catalog:" or "workspace:*".
    for value in found:
        candidate = value.lstrip("^~=v")
        if SEMVER.fullmatch(candidate):
            return candidate
    die(f"{manifest} has no version pin for {name}")


def native_expectations(patcher_dir: Path, installed_version: str) -> tuple[str, str] | None:
    marker = patcher_dir / ".opencode-termux-native-pins"
    # A previous on-device patch records the pins of the natives it carried.
    path = marker if marker.is_file() else None
    if path is None:
        runtime_marker = patcher_dir.parent / ".opencode-termux-native-pins"
        path = runtime_marker if runtime_marker.is_file() else None
    if path is not None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data["opentui"], data["bun_pty"]
        except (OSError, ValueError, KeyError):
            log(f"ignoring unreadable native pin marker: {path}")
    lock_path = patcher_dir / "supply-chain-lock.json"
    if not lock_path.is_file():
        # Running from a repository checkout rather than the installed runtime.
        lock_path = patcher_dir.parent / "tools/supply-chain-lock.json"
    try:
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        entry = lock["opencode"][installed_version]
        return entry["opentui_version"], lock["bun_pty"]["ref"].lstrip("v")
    except (OSError, ValueError, KeyError, TypeError):
        return None


def install_tui_slot(src: Path, installed_lib: Path, slot_suffix: str) -> None:
    installed = sorted(installed_lib.glob("libopentui*.so"))
    if len(installed) != 1:
        die(f"expected exactly one installed libopentui*.so, found {[p.name for p in installed]}")
    slots = sorted(
        path
        for path in (src / "node_modules/.bun").glob("*/node_modules/@opentui/core-*/*")
        if path.name in ("libopentui.so", "libopentui.dylib", "opentui.dll")
    )
    if not slots:
        die("no @opentui native slots found after bun install")
    if not any(slot_suffix in str(path) for path in slots):
        die(f"the {slot_suffix} OpenTUI slot is missing from the installed packages")
    for slot in slots:
        if "core-linux-" in str(slot.parent):
            shutil.copyfile(installed[0], slot)
        else:
            slot.write_bytes(b"")
    log(f"installed the Bionic OpenTUI library in {len(slots)} slot(s)")


def smoke_test(lib_dir: Path, version: str, pty_name: str, prefix: Path) -> None:
    env = os.environ.copy()
    env.update(
        {
            "OPENCODE_DISABLE_AUTOUPDATE": "1",
            "SSL_CERT_FILE": str(prefix / "etc/tls/cert.pem"),
            "BUN_PTY_LIB": str(lib_dir / pty_name),
            "OPENCODE_PARCEL_WATCHER_PATH": str(lib_dir / "watcher.node"),
        }
    )
    result = run(
        [
            "bun",
            "--smol",
            "--no-install",
            "--no-env-file",
            "--no-warnings",
            "--use-system-ca",
            f"--config={lib_dir}/bunfig.toml",
            f"--user-agent=opencode/latest/{version}/cli",
            lib_dir / "index.js",
            "--version",
        ],
        env=env,
        capture=True,
    )
    expected = f"opencode v{version}"
    actual = (result.stdout or "").strip()
    if actual != expected:
        die(f"runtime smoke test returned {actual!r}, expected {expected!r}")


def rewrite_install_path(lib_dir: Path, final_lib: Path) -> None:
    staging = str(lib_dir)
    final = str(final_lib)
    for script in lib_dir.rglob("*.js"):
        data = script.read_bytes()
        if staging.encode() in data:
            script.write_bytes(data.replace(staging.encode(), final.encode()))
    for script in lib_dir.rglob("*.js"):
        if staging.encode() in script.read_bytes():
            die(f"unresolved staging path in {script.name}")


def suppress_update_prompt(runtime: Path, version: str, arch_field: str) -> None:
    try:
        metadata = fetch_json(RELEASE_METADATA_URL)
        remote = metadata.get("version")
        if not isinstance(remote, str) or not SEMVER.fullmatch(remote):
            raise ValueError(f"invalid remote version: {remote!r}")
        if semver_key(remote) > semver_key(version):
            log(f"official runtime {remote} is newer; leaving the update prompt enabled")
            return
        runtime_id = metadata.get("runtimeId")
        archive = metadata.get(arch_field)
        if not runtime_id or not isinstance(archive, str) or not re.fullmatch(r"[a-f0-9]{64}", archive):
            raise ValueError("remote metadata is missing the runtime identity")
        write_marker(runtime / ".opencode-termux-deferred-version", remote)
        write_marker(runtime / ".opencode-termux-deferred-runtime-id", str(runtime_id))
        write_marker(runtime / ".opencode-termux-deferred-archive-sha256", archive)
        log(f"deferred the official {remote} runtime prompt for this patched install")
    except Exception as error:  # network/parse failures must not fail the patch
        log(f"could not refresh the update deferral: {error}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, default=Path(os.environ.get("OPENCODE_RUNTIME", "/data/data/com.termux/files/usr/lib/opencode-termux")))
    parser.add_argument("--version", help="upstream OpenCode version (default: latest official v2.x.y)")
    parser.add_argument("--commit", help="upstream git commit (default: resolved from the version tag)")
    parser.add_argument("--allow-native-reuse", action="store_true", help="proceed even if upstream native pins moved")
    parser.add_argument("--force", action="store_true", help="allow reinstalling the same or an older version")
    parser.add_argument("--dry-run", action="store_true", help="build and smoke-test without activating")
    parser.add_argument("--with-web-ui", action="store_true", help="also build the web UI (slower and memory-heavy on device)")
    parser.add_argument("--keep", action="store_true", help="keep the build directory")
    parser.add_argument("--workdir", type=Path, help="reuse a specific build directory (kept)")
    parser.add_argument("--install-deps", action="store_true", help=argparse.SUPPRESS)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    prefix = Path(os.environ.get("PREFIX", "/data/data/com.termux/files/usr"))
    runtime = args.runtime.resolve()
    installed_lib = runtime / "lib/opencode"
    patcher_dir = Path(__file__).resolve().parent

    machine = subprocess.run(["uname", "-m"], text=True, capture_output=True, check=True).stdout.strip()
    if machine == "aarch64":
        arch_name, opencode_arch = "aarch64", "arm64"
        pty_name, slot_suffix = "librust_pty_arm64.so", "core-linux-arm64-musl"
        fff_android, arch_field = True, "archiveSha256"
    elif machine == "x86_64":
        arch_name, opencode_arch = "x86_64", "x64"
        pty_name, slot_suffix = "librust_pty_x86_64.so", "core-linux-x64-musl"
        fff_android, arch_field = False, "archiveSha256X86_64"
    else:
        die(f"unsupported architecture: {machine}")

    for command in ("bun", "git"):
        if shutil.which(command) is None:
            die(f"{command} is required")

    installed_version = read_marker(runtime / ".opencode-termux-version")
    if not installed_version:
        die(f"no managed runtime is installed at {runtime}")
    installed_id = read_marker(runtime / ".opencode-termux-runtime-id")
    if installed_id != RUNTIME_ID:
        die(f"unsupported runtime generation {installed_id!r}; expected {RUNTIME_ID!r}")
    if not (installed_lib / "index.js").is_file():
        die(f"runtime bundle is missing: {installed_lib / 'index.js'}")
    for required in (installed_lib / pty_name, installed_lib / "watcher.node", runtime / "bin/opencode"):
        if not required.is_file():
            die(f"required runtime file is missing: {required}")

    version, commit = resolve_upstream(args.version, args.commit)
    log(f"target: OpenCode {version or '(from commit)'} at {commit}")

    work = args.workdir.resolve() if args.workdir else Path(tempfile.mkdtemp(prefix="opencode-patch-"))
    work.mkdir(parents=True, exist_ok=True)
    keep_work = args.keep or args.workdir is not None
    if shutil.disk_usage(work).free < MIN_FREE_BYTES:
        die(f"not enough free space in {work} (need at least {MIN_FREE_BYTES // (1024 * 1024)} MiB)")

    activated = False
    staging_root = runtime.parent / f".opencode-termux-patch-{os.getpid()}"
    backup = runtime.parent / f".opencode-termux-backup-{os.getpid()}"
    try:
        src = checkout_source(work, commit)
        declared = source_version(src)
        if version and version != declared:
            die(f"upstream tag v{version} contains package version {declared}")
        version = declared
        log(f"source version: {version}")

        if not args.force and semver_key(version) <= semver_key(installed_version):
            die(f"installed version {installed_version} is not older than {version}; use --force to rebuild")

        opentui_pin = package_pin(src, "package.json", "@opentui/core")
        pty_pin = package_pin(src, "packages/core/package.json", "bun-pty")
        expected = native_expectations(patcher_dir, installed_version)
        if expected is not None and (opentui_pin, pty_pin) != expected:
            message = (
                f"upstream native pins moved (OpenTUI {opentui_pin} vs {expected[0]}, "
                f"bun-pty {pty_pin} vs {expected[1]}); the installed Bionic natives may be incompatible"
            )
            if not args.allow_native_reuse:
                die(message + ". Rebuild the natives, or pass --allow-native-reuse to try anyway.")
            log("warning: " + message)
        else:
            log("native dependency pins match the installed Bionic modules")

        bun_version = run(["bun", "--version"], capture=True).stdout.strip()
        log(f"Termux Bun: {bun_version}")
        python = sys.executable

        def tool(name: str) -> Path:
            for candidate in (patcher_dir / "tools" / name, patcher_dir.parent / "tools" / name):
                if candidate.is_file():
                    return candidate
            die(f"patcher tool is missing: {name}")

        run([python, tool("patch-opencode-source.py"), src], env={**os.environ, "OPENCODE_BUN_VERSION": bun_version})
        run([python, tool("patch-opencode-bundle.py"), "--target-arch", arch_name, src])
        run(
            [
                "bun", "install", "--ignore-scripts",
                "--filter", "opencode", "--filter", "@opencode/cli", "--filter", "@opencode/app",
                "--os=*", "--cpu=*", "--libc=*",
            ],
            cwd=src,
        )
        run([python, tool("patch-opentui-ffi.py"), src])
        run([python, tool("patch-opentui-loader.py"), src])
        if fff_android:
            run([python, tool("patch-fff-android.py"), src])
        install_tui_slot(src, installed_lib, slot_suffix)

        if staging_root.exists():
            shutil.rmtree(staging_root)
        staging_lib = staging_root / "lib/opencode"
        staging_lib.mkdir(parents=True)
        env = os.environ.copy()
        env.update(
            {
                "OPENCODE_CHANNEL": "latest",
                "OPENCODE_VERSION": version,
                "OPENCODE_TARGET": f"linux-{opencode_arch}-android",
                "OPENCODE_INSTALL_DIR": str(staging_lib),
            }
        )
        build_command = ["bun", "run", "script/build.ts", "--skip-install"]
        if not args.with_web_ui:
            # The terminal product does not need the browser UI, and Vite is
            # the most memory-hungry step on a phone.
            build_command.append("--skip-web-ui")
            log("skipping the web UI build (pass --with-web-ui to include it)")
        run(build_command, cwd=src / "packages/cli", env=env)
        built = src / "packages/cli/dist" / f"cli-linux-{opencode_arch}-android/lib"
        if not (built / "index.js").is_file():
            die(f"the build did not produce {built / 'index.js'}")
        shutil.copytree(built, staging_lib, dirs_exist_ok=True)

        # Native modules that the bundle loads from the install directory.
        shutil.copy2(installed_lib / pty_name, staging_lib / pty_name)
        shutil.copy2(installed_lib / "watcher.node", staging_lib / "watcher.node")
        (staging_lib / "bunfig.toml").write_text("", encoding="utf-8")
        if not list(staging_lib.glob("libopentui*.so")):
            die("the build emitted no libopentui asset")

        (staging_root / "bin").mkdir(parents=True, exist_ok=True)
        launcher = (runtime / "bin/opencode").read_text(encoding="utf-8")
        launcher = re.sub(r"opencode/latest/[^/\"]+/cli", f"opencode/latest/{version}/cli", launcher)
        (staging_root / "bin/opencode").write_text(launcher, encoding="utf-8")
        (staging_root / "bin/opencode").chmod(0o755)

        write_marker(staging_root / ".opencode-termux-version", version)
        write_marker(staging_root / ".opencode-termux-runtime-id", RUNTIME_ID)
        repo_dir = read_marker(runtime / ".opencode-termux-repo-dir")
        if repo_dir:
            write_marker(staging_root / ".opencode-termux-repo-dir", repo_dir)
        digest = hashlib.sha256((staging_lib / "index.js").read_bytes()).hexdigest()
        write_marker(staging_root / ".opencode-termux-archive-sha256", digest)
        write_marker(staging_root / ".opencode-termux-patch-source", f"{commit} {version}")
        write_marker(
            staging_root / ".opencode-termux-native-pins",
            json.dumps({"opentui": opentui_pin, "bun_pty": pty_pin}, sort_keys=True),
        )
        if (runtime / "THIRD_PARTY_NOTICES.md").is_file():
            shutil.copy2(runtime / "THIRD_PARTY_NOTICES.md", staging_root / "THIRD_PARTY_NOTICES.md")
        # The patcher itself survives the swap.
        shutil.copytree(patcher_dir, staging_root / "patcher", dirs_exist_ok=True)

        smoke_test(staging_lib, version, pty_name, prefix)
        rewrite_install_path(staging_lib, runtime / "lib/opencode")
        log("staged runtime passed its smoke test")

        if args.dry_run:
            log(f"dry run: {staging_root} was not activated")
            return 0

        if backup.exists():
            die(f"a previous backup exists at {backup}; restore or remove it first")
        moved = False
        try:
            if runtime.exists():
                runtime.rename(backup)
                moved = True
            staging_root.rename(runtime)
            result = run(
                [runtime / "bin/opencode", "--version"],
                env={**os.environ, "OPENCODE_DISABLE_AUTOUPDATE": "1", "SSL_CERT_FILE": str(prefix / "etc/tls/cert.pem")},
                capture=True,
            )
            actual = (result.stdout or "").strip()
            if actual != f"opencode v{version}":
                die(f"activated runtime returned {actual!r}")
        except BaseException:
            if moved:
                if runtime.exists():
                    shutil.rmtree(runtime, ignore_errors=True)
                if backup.exists():
                    backup.rename(runtime)
            raise
        activated = True
        shutil.rmtree(backup, ignore_errors=True)
        suppress_update_prompt(runtime, version, arch_field)
        log(f"OpenCode {version} is installed. Restart opencode to use it.")
        return 0
    finally:
        if not activated and staging_root.exists():
            shutil.rmtree(staging_root, ignore_errors=True)
        if not keep_work:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
