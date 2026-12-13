# VM Rollout

The integrated rollout is driven by `scripts/config/config.toml`; there are no
rollout command-line options.

## 1. Build deployment artifacts on NixOS

After `build-vms` has produced finished QCOW2/UEFI pairs, create the compressed
VMware images and checksum sidecars:

```text
./scripts/mct-vm.py build-rollout-images
```

For every selected active VM this produces the committed VMware pair
(example classroom hostname):

```text
bunny12.vmdk.zst
bunny12.vmdk.zst.sha256
```

For a classroom amd64 VM listed as `linux-amd64` in
`scripts/config/private-devices.csv`, it additionally produces:

```text
bunny12.qcow2.zst
bunny12.qcow2.zst.sha256
```

The SHA256 sidecar always verifies the compressed `.zst` file.

The conversion uses temporary `.building.vmdk` / `.building.vmdk.zst` files.
The final image plus a valid sidecar is the success state; a later normal run
skips it. To deliberately regenerate these artifacts use:

```text
./scripts/mct-vm.py reset-rollout-images
./scripts/mct-vm.py build-rollout-images
```

The rollout CSV is deliberately not modified. Filenames are derived from the
VM name and the expected SHA256 comes from the sidecar.

## 2. Stage the rollout SSD

Configure a dedicated directory on the mounted SSD:

```toml
[rollout]
staging_dir = "/run/media/bernd/MCT-ROLLOUT/NixOS-Bunny"
windows_vm_directory = 'C:\MCT_VMS'
windows_domain = "GBS"
```

`stage-rollout` stages the school VMs selected by `[run].vms_include` /
`vms_exclude`. School images are read from
`<vm_images_root>/amd64/<golden-stem>/` and copied to `<staging_dir>/images/`,
regardless of the current build architecture. `check-config` reports these
school staging paths. On the staged SSD, `rollout` derives the image source
from the directory containing the deployment tree; it always uses its root
`images/` directory. There is no `images/` directory needed in the development
repository and no separate configuration key for this path. When updating an
older rollout medium, restage it so that its scripts and configuration match.
In classroom mode, `private-devices.csv` is resolved against the classroom
assignments and a self-contained `private/` tree is staged with the required
amd64/arm64 artifacts for the same selected students. Every selected artifact
must exist and pass its checksum before the SSD is modified.

```text
./scripts/mct-vm.py stage-rollout
```

The staged directory contains only the explicitly listed deployment tooling,
rollout/cleanup documentation, root `images/`, `scripts/tools/zstd.exe`, and
both decrypted rollout CSVs. Use a clean dedicated directory; unexpected old
root/image entries are rejected, not removed automatically. The managed
`doc/`, `scripts/`, `images/` and `private/` contents are replaced; `logs/` is kept. In classroom mode it also contains `private/manifest.csv`,
`private/images/{amd64,arm64}/` and one `students/<forgejo>-<bunnyXX>/INFO.txt`
folder per student with private devices. Private/local repositories under
`repos/` are explicitly excluded.

## 3. Roll out from a Windows teacher PC

`rollout` is intentionally amd64-only. ARM64 artifacts on the SSD are private
device images and are never deployed to school PCs by this command.


Requirements are Python 3.11+ and the standard Windows tools used by rollout
(`robocopy`, Task Scheduler RPC, PowerShell/certutil, administrative shares):

```text
python scripts\mct-vm.py rollout
```

Before contacting any classroom PC, rollout requires `ROLLOUT-STAGED.txt`
with matching mode, architecture, image count and exact staged VM names. The
image directory must contain exactly the recorded image/sidecar pairs. The
rollout selection must be a subset of that set. An incomplete or interrupted
stage is rejected, including in emergency and dry-run modes. An older marker
without the VM list requires a fresh stage. Selected sidecars are parsed before
deployment; the normal remote checksum verification is unchanged. A PC that
fails the reachability check is an error.

For a test run set `run.dry_run = true`. `run.rollout_include` and
`run.rollout_exclude` select target rows and may be changed on the SSD without
restaging, provided all selected VMs are present. For example, stage `I3A` with
`vms_include = ["I3A"]`, deploy a pilot with `rollout_include = ["00"]` (if
that VM is in I3A), then change it on the SSD to `["I3A"]`. To ignore an existing remote SHA
marker and redeploy, set `run.redeploy_even_if_current = true` temporarily.

Normal rollout copies the compressed image, verifies its SHA256 on the target,
writes the remote verification marker and unpacks remotely.
`rollout_without_verification = true` remains the emergency path and writes an
emergency manifest instead of claiming normal remote verification.

## Protected Windows layout

The configured root must be a normal direct child of `C:\`; all paths derive
from `windows_vm_directory`. New installations use `C:\MCT_VMS`. The old
`C:\Virtual_Machines` layout is never migrated, modified or used by rollout.
Use the independent legacy cleanup script when appropriate.

```
C:\MCT_VMS\tools\zstd.exe
C:\MCT_VMS\staging\sharky00\sharky00.vmdk.zst
C:\MCT_VMS\sharky00\sharky00.vmdk
```

The local elevated teacher session creates and verifies SID-based ACLs via
C$. The root permits ordinary users to traverse/list, not create or delete;
`tools` and `staging` are admin/SYSTEM only. Each VM directory permits just
its assigned domain user to create VMware lock files and modify its disk.
The directory itself is administrator-owned and not replaceable by that user.
The VMX remains wherever VMware created it; select the new disk path manually.

The on-demand SYSTEM tasks use the Windows Task Scheduler COM API over the
same remote service, with no scheduled date or trigger. Commands use only
protected paths. A `task.pending` file left in staging indicates uncertain
task state: inspect the named task on that PC and remove it only after
confirming it is no longer running, before removing the guard and retrying.
No automatic fallback is allowed if task cleanup cannot be confirmed.

A verified compressed marker and a separate published marker are distinct;
only the latter, matching the current SID and verified ACLs, allows a skip.
The VMDK itself is mutable student data, not a checksum-verified immutable disk.
Emergency rollout still uses the protected staging and ACL publication steps.

Run outside lessons with VMs completely powered off (not suspended), and no
concurrent rollout or student access during replacement. A lock/snapshot/extra
file or open disk blocks replacement; external VMX suspend state cannot be
reliably detected by the rollout. Unexpected ACLs, reparse points and hard
links cause failure rather than repair. A failed publication may leave an
administrator-only incoming/retired directory in staging; inspect it before
retrying. No recursive deletion of a student-writable VM tree is performed.

Windows acceptance testing is necessary: PowerShell 5.1 must permit the local
.NET `Add-Type` helper, the remote Task Scheduler RPC must work, and VMware
must be tested under an actual ordinary student account. Linux unit tests do
not establish that the real NTFS ACLs or VMware access are correct.

## Temporary exam fallback: emergency-acl

Only use if a published Sharky VM cannot start because of Windows ACLs.
On the staged Windows teacher SSD, set lockdown/amd64, select `rollout_include`
(and `rollout_exclude`) as usual, e.g. `["00"]` or `["I3A"]`, then run:

```text
python scripts\mct-vm.py emergency-acl
```

`dry_run = true` prints the selection without contacting AD or any PC. For
actual recovery close VMware completely on all selected PCs (no suspended VM,
no rollout or other access to the VM directory), and type `FULL CONTROL` once.
Only the assigned AD SID receives FullControl on its own published VM directory
and VMDK; the administrator/SYSTEM ownership and ACLs are retained. The root,
other VMs, tools, staging, VMX, disk contents and guest firewall are not changed.
No compressed images, checksum files or remote tasks are required. The command
refuses unexpected ACLs, reparse points, hard-linked disks, open disks and
unexpected directory entries (e.g. stale VMware locks; review them manually).
A retry can finish a partial change or report an already relaxed VM. The
command continues after individual failures and returns nonzero if any fail.
Review `logs/emergency-acl-*.log` for the result and original ACLs.

After FullControl the VM directory must be treated as student-controlled;
normal rollout intentionally rejects it. Do not blindly restore its ACLs or
reuse its contents as trusted input. Revert the isolated implementation commit
after the exam and restage/remove the old SSD tooling. Reverting Git does not
undo ACL changes already applied to the classroom PCs.
