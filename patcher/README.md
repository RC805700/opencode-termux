# On-device patcher

Rebuilds the OpenCode JavaScript bundle from pinned upstream source directly in
Termux, reusing the verified Bionic native modules (OpenTUI, PTY and the parcel
watcher) from the installed runtime.

The installer copies this directory into `$PREFIX/lib/opencode-termux/patcher`
and copies the Python patch tools next to it, so the patcher keeps working after
first install without an external checkout.

## Usage

```bash
opencode-termux patch                 # patch to the latest official v2.x.y
opencode-termux patch --version 2.3.2 # patch to an explicit version
opencode-termux patch --dry-run       # build and smoke-test, do not activate
opencode-termux patch --install-deps  # install python automatically if missing
```

Useful options:

| Option | Purpose |
| --- | --- |
| `--version X.Y.Z` | Upstream version to patch (default: latest v2.x.y tag). |
| `--commit SHA` | Exact upstream commit instead of resolving a tag. |
| `--allow-native-reuse` | Continue even if upstream moved the OpenTUI/bun-pty pins. |
| `--force` | Allow rebuilding the same or an older version. |
| `--dry-run` | Assemble and smoke-test the new runtime without activating it. |
| `--with-web-ui` | Also build the browser UI. It is skipped by default because Vite is the heaviest step on a phone. |
| `--keep` / `--workdir DIR` | Keep the source/build directory for inspection. |

## How it works

1. Resolve the upstream tag and verify the pinned commit.
2. Apply the JavaScript-level patches from `tools/`.
3. Install dependencies with Termux Bun and build the Android bundle target.
4. Copy the Bionic native modules from the installed runtime.
5. Smoke-test the staged runtime, rewrite its install path, then swap it in
   transactionally. A failed activation restores the previous runtime.

## Limits

- It replaces only the JavaScript layer. A native ABI change (OpenTUI, PTY or
  watcher) must be rebuilt with the full CI pipeline; the patcher refuses when
  upstream native pins move unless `--allow-native-reuse` is passed.
- `python3`, `bun` and `git` are required. The patcher does not install them
  unless `--install-deps` is passed (and only for Python).
- Recovery: `opencode-termux doctor`, then `opencode-termux install` or
  `opencode-termux update` from the managed checkout.
