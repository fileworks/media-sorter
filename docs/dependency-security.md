# Dependency security policy

Release CI audits the locked shipped dependency sets: backend plus `local-ai`, frontend
production dependencies, and the Rust desktop lock. Scanner versions are pinned in
generated workflows and printed in job logs.

Suppressions live in `dependency-audit-suppressions.json`. Each entry has an advisory,
ecosystem, exact dependency-set scope, owner, reachability evidence, creation date, and
an expiry no more than 90 days later. CI rejects malformed or expired entries before
invoking the scanner. The Python and Rust audits read the file. npm advisories are not suppressible through this file; a
vulnerable production npm lock must be upgraded.

## Rust warning inventory

These RustSec notices are warnings, not vulnerabilities. They stay visible in the
`cargo audit` output and concern Linux desktop notifications only; the Windows and macOS
packages do not contain these crates.

| Crate | Current route | Plan |
|---|---|---|
| `zbus_names`, `zvariant`, `zvariant_derive` (unmaintained) | `tauri-plugin-notification` → `notify-rust` → `zbus` | Remove with the parent upgrade; do not add direct pins that hide the parent |

The Pillow advisory `GHSA-rr9w-vmjp-9cg9` has a suppression until 2027-01-31. It needs an
ImageMath calculation, which MediaSorter never runs, and no fixed release exists yet.
