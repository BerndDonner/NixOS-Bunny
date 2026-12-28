# VM Rollout

The integrated rollout is driven by `scripts/config/rollout.toml`; there are no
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
The final image plus a matching checksum and VM provenance record is the success state; a later normal run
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
repository and no separate configuration key for this path. Use a fresh dedicated directory for each rollout; an older rollout medium is not migrated.
In classroom mode, `private-devices.csv` is resolved against the classroom
assignments and a self-contained `private/` tree is staged with the required
amd64/arm64 artifacts for the same selected students. Every selected artifact
must exist and pass its checksum before the SSD is modified.

```text
./scripts/mct-vm.py stage-rollout
```

The staged directory contains only the explicitly listed deployment tooling,
rollout/cleanup documentation, root `images/`, `scripts/tools/zstd.exe`, and
the active mode's decrypted CSV and baked rollout state. Use a clean dedicated directory; unexpected old
root/image entries are rejected, not removed automatically. The managed
`doc/`, `scripts/`, `images/` and `private/` contents are replaced; `logs/` is kept. In classroom mode it also contains `private/manifest.csv`,
`private/images/{amd64,arm64}/` and one `students/<forgejo>-<bunnyXX>/INFO.txt`
folder per student with private devices. The local working copies listed in
`[repositories]` are not copied to the SSD; the staged configuration can be
loaded even when these teacher-side paths do not exist.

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
stage is rejected, including in emergency and dry-run modes. Older formats are rejected; use a new stage. Selected sidecars are parsed before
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
Retire old installations separately using the tools saved with their original
rollout medium. Do not mix rollout generations in one staging directory.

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

## Remove deployed exam VMs after verified submission

Run from the original staged SSD on the elevated Windows teacher PC. First
verify **every** staged student's complete submission in Forgejo, revoke
student repository access, fully power off all exam VMs (not suspend),
close VMware, log off student sessions, and ensure no concurrent rollout or
access to the VM directories. An external VMX may hold suspend state that
cannot be detected by inspecting the disk.

The mode and architecture are baked at staging. Cleanup uses
the complete original staged set and all attempted PC mappings from
`logs/rollout-targets.jsonl`, regardless of current pilot selection.
The medium cannot be restaged after a rollout attempt; choose a fresh
directory for each rollout. Cleanup checks the expected image SHA and SID
against the protected verified or emergency-unverified deployment marker.
Unknown or mismatched published disks are never deleted.
This command never operates in classroom mode.

First set `[run].dry_run = true` and run:

```text
python scripts\mct-vm.py cleanup-rollout
```

This dry run inspects the actual remote paths, ACLs and exclusive access;
it does not modify the remote computers. Review its output and log. Change
`dry_run = false`, run the same command, and explicitly type
`DELETE EXAM VMS` to confirm permanent deletion. Do not confirm until all
submissions are verified.

For each originally staged or recorded target the command removes only:

- `C:\MCT_VMS\sharkyXX\sharkyXX.vmdk` and the whole empty VM directory;
- `C:\MCT_VMS\staging\sharkyXX`, including the compressed VMDK.ZST,
  checksum and deployment markers, and recognized temporary image files;
- remaining recognized `mct-unpack-sharkyXX-<number>.cmd` files in
  the protected tools directory, if no uncertain task guard exists.

All paths derive from the configured root and VM prefix. No recursive
deletion is used. It never removes other VM directories, the shared tools or
staging parent directories, local SSD images, external VMX files, or Forgejo
repositories. Other VMX/profile files must be removed separately by students.

A VM with unexpected ACLs, reparse points, hardlinks, lock/snapshot/extra
files, an open disk, a pending SYSTEM task, or interrupted publication
directories is **not** forcibly cleaned. Inspect and resolve the problem
before retrying. The command continues with other staged or recorded targets and
returns nonzero if any fail. Absent VM/staging directories on an accessible
host are already clean. Inspect the `logs/cleanup-rollout-*.log` audit for
actual deletions or failures; an interrupted run may have partially removed
a VM. Do not remove a pending-task guard unless Task Scheduler confirms that
the task is retired. The Linux unit tests do not replace acceptance testing
on a Windows teacher PC: inspect in dry run first, then test one shutdown VM
before scheduling the actual exam rollout. The cleanup command deliberately ignores rollout filters.

Staging checks free space conservatively before invalidating an existing medium.
Existing exam VMs are not overwritten, including forced/emergency redeployment.
