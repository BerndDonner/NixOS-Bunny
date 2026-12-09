# Retire the legacy Windows rollout

Run from an elevated Windows terminal in a maintenance window, with all
student sessions logged off, old VMs fully shut down (not suspended), and no
concurrent rollout. The old directory was writable by unprivileged users;
inspection and deletion are separate operations and cannot exclude races with
concurrent writers. Do not use this script on a suspected compromised host
without coordinating with IT.

From the repository root:

    python scripts\cleanup-legacy.py tasks
    python scripts\cleanup-legacy.py tasks --apply
    python scripts\cleanup-legacy.py tools
    python scripts\cleanup-legacy.py tools --apply

After all old VMs have been replaced:

    python scripts\cleanup-legacy.py all
    python scripts\cleanup-legacy.py all --apply

Each invocation defaults to a dry run. The tools/all stages perform phase 0
on all selected PCs first, then inspect the entire old directory and remove
only the selected scope on PCs that pass inspection. No interactive prompts.
Use --pc S40404-13 (repeatable) to limit the run to known CSV PCs.
The two rollout CSVs supply PC, student name and expected VM IDs, including
commented assignments. No current rollouts or VMX files are modified.

Only identifiable idle legacy MCT rollout tasks are removed. A running,
queued or ambiguous task is reported, not stopped. New C:\MCT_VMS tasks
are ignored. Unexpected old task actions are logged in full; clearly
identified idle legacy tasks are removed but file cleanup is blocked for
that PC in that run. Re-run only after resolving warnings.

The old layout, observed inherited ACLs and local trusted zstd.exe are used
as a conservative baseline, not proof of past integrity. Unknown entries,
unexpected VM IDs, lock directories, reparse points, unexpected hard links,
different owners/ACLs and unexpected tool contents block file cleanup for
the PC. Historical zstd versions or different legitimate owners can cause
false positives; investigate rather than force-delete. The observed inherited
directory ACL variant with an inherit-only Authenticated Users ACE is accepted.
An old VM image or its sidecars may be owned by the uniquely assigned Windows
account resolved in the configured domain; this exception never applies to
tools or directories. Historical sha256sum markers may include the exact image
filename. Large images are
not hashed; a valid marker or name is not proof of integrity. Unknown
directories and reparse points are not traversed. A log under logs/ contains
inventory, warnings, diagnostic metadata and actual deleted paths, with
student names and PC names. Review warnings even after a subsequent clean
run. A deletion error can leave a partly removed directory; retry only
after review. No automatic migration or fallback to the old layout.

The script is temporary; remove it once the old rollout is retired.
