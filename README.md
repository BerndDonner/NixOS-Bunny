# NixOS-Bunny — MCT VM configuration

NixOS configuration for Microcontrollertechnik classroom and exam VMs.

The repository builds a shared `golden` image and derives classroom (`bunnyXX`)
and exam (`sharkyXX`) VMs from it. It is intentionally
separate from the generated course repositories (`MCT_I3A`, `MCT_E3A`, ...):
Bunny provides OS/user/Git identity and recovery tooling; the course repository
provides `upmaster`,
pre-commit policy and VS Code course protection.

## Git identity model

The assignment CSVs supply `full_name` and `email` for a local Git identity
file (`~/.config/mct/identity.gitconfig`). Home Manager includes that file at
Git runtime; it never reads the personal values during Nix evaluation.
Classroom provisioning calls `_config/setup.sh --student <forgejo>` to set
`mct.student` in the course repository's `.git/config`. The Forgejo login,
student branch and student folder share that technical key. `course` selects
the source repository on the build host; it is not a Git setting in the VM.
Lockdown repositories need only the ordinary Git author identity.

The flake exposes generic `golden`, classroom and lockdown configurations for
the configured prefixes and IDs 00–99. No per-student host files are generated.
Rebuild with an explicit architecture: `sudo nixos-rebuild switch --flake .#golden-amd64`
(or `golden-arm64`, `bunny00-amd64`, etc.). An unqualified hostname
selector deliberately fails with a hint instead of guessing the architecture.

## Safe Git defaults

The global Git configuration intentionally avoids implicit history rewriting:

```text
pull.rebase       = false
pull.ff           = only
rebase.autoStash  = false
merge.ff          = only
fetch.prune       = true
rerere.enabled    = true
```

Thus an accidental Pull may perform a harmless fast-forward, but it aborts on
divergence instead of creating a merge or starting a rebase.

Automatic repository maintenance is disabled:

```text
gc.auto           = 0
maintenance.auto  = false
```

This does **not** fix cloning directly onto a Windows/SMB network drive. The
known classroom workaround remains: clone on a local drive and then move the
complete repository to the network drive. Disabling automatic maintenance only
reduces later surprise repack operations.

## Teacher repositories and deployments

Keep independent working copies side-by-side, normally in `~/GitHub/`:

```text
GitHub/
  NixOS-Bunny/
  MCT-Lernpfad/         # canonical GitHub working copy
  MCT_I3A/
  MCT_E3A/
  SA1_I3A/
  MCT_AP26/
  MCT-Template/
  golden-files-to-copy/
```

The previous `NixOS-Bunny/repos/` directory is no longer used. No symlinks,
Git submodules, extra local mirror clone or recurring migration logic are needed.
Move existing independent checkouts as complete directories, not by cloning
over them. Keep their local branches, remotes, uncommitted changes and reflogs.
For MCT-Lernpfad, retain the existing GitHub checkout and retire the old mirror
only after reviewing its local changes and confirming its refs are preserved.

`scripts/config/golden.toml` contains the Golden overlay inventory;
`scripts/config/vms.toml` contains the course and teacher repository inventory. Each
`[repositories.<name>]` defines the local `path` (relative to NixOS-Bunny,
or absolute). A missing `guest` table means teacher-only. For example:

```toml
[repositories.MCT-Lernpfad]
path = "../MCT-Lernpfad"
guest = { method = "git", origin = "https://forgejo.meisterk.de/Microcontrollertechnik/MCT-Lernpfad.git", checkout = "master", setup = "learning-path" }

[repositories.MCT_I3A]
path = "../MCT_I3A"
guest = { method = "git", origin = "https://forgejo.meisterk.de/Microcontrollertechnik/MCT_I3A.git", checkout = "classroom" }

[repositories.golden-files-to-copy]
path = "../golden-files-to-copy"
guest = { method = "overlay", destination = "~" }

[deployment.golden]
shared = ["golden-files-to-copy"]

[deployment.classroom]
shared = ["MCT-Lernpfad"]
I3A = ["MCT_I3A"]
E3A = ["MCT_E3A"]

[deployment.lockdown]
shared = ["MCT-Lernpfad"]
I3A = ["SA1_I3A"]
```

The full current configuration contains all referenced repository entries.
A deployment consists of the stage's `shared` list plus the selected row's
class list (exact CSV class key); a repeated repository between the two
lists is installed only once. There is deliberately no separate shared
deployment stage. Only golden overlays may use `method = "overlay"`.
They are applied in listed order from the local tree, including uncommitted
files; overlapping overlay paths are overwritten in order. Git deliveries
use the registry name as the home-directory name and an explicit
credential-free HTTPS origin on the configured Forgejo host, independent
of the teacher's local remote(s). Checkout policies:

- `classroom`: restore the teacher's master or the personal student branch,
  with required classroom setup (exactly one primary per mapped class).
- `source-branch`: use the named current local source branch for a lockdown
  exam (exactly one primary per mapped class); origin contains `{student}`.
- A fixed branch such as `master`: transfer only that committed branch for
  supplemental Git repositories. The optional `setup = "learning-path"`
  retains the native viewer's special offline preparation.

Supplemental Git repositories may be selected in either VM mode; ordinary
ones appear in the workspace alongside the primary, while the learning path
uses its own directory/viewer. A source used by several classes is bundled
once per build. Unknown entries or missing selected class mappings fail
instead of falling back to inferred repo names. No teacher credentials or
local remotes are copied into guests. Windows staging never needs the local
source checkouts.

### Teacher repository tools

From the repository root (or invoke the scripts by path from elsewhere):

```sh
./scripts/repo-status.py
./scripts/pull-repos.py
./scripts/make-chatgpt-bundle.py [output.zip]
```

These tools handle NixOS-Bunny and all entries in `[repositories]`, including
teacher-only candidates, not unrelated checkouts under GitHub. They require
Python 3 and Git. `repo-status.py` is read-only and shows branch, HEAD, local
remote names, status, guest delivery and deployment membership. Missing
inventory checkouts are reported, even if not selected for a VM.

`pull-repos.py` fetches configured local remotes and fast-forwards existing
local branches to their remote upstreams where possible. Ahead branches are
kept; branches without remote upstreams are skipped. Divergence, missing
upstreams, blocked worktrees and fetch failures are reported with a nonzero
exit status; other branches/repositories are still processed where safe.
No checkout, push, automatic merge commit, rebase or stash is performed.
Run without concurrent Git operations on these repositories.

`make-chatgpt-bundle.py` does not fetch. It exports one Git bundle per
repository (all local branches plus HEAD, with reachable history), together
with `GIT-STATE.txt`, into a ZIP. The archive's virtual `repos/*.bundle`
layout is retained for portability; it is not the physical checkout layout.
Remote-only refs, uncommitted changes and untracked files are not included.
Historical committed content, including personal data, may be included:
review before sharing. Run the pull tool first yourself if an up-to-date
export is needed.

## Recovery aliases

The global configuration keeps the teacher's fast recovery tools:

```text
git st
git lg
git br
git up
git current <path>
git incoming <path>
git undo
git discard
git reset-to-remote [branch] [--clean]
git abort-op
git doctor
```

`git doctor` is read-only and summarizes repository, branch, upstream,
ahead/behind, `mct.student`, current operation, status, remotes and recent
commits.

`git reset-to-remote` aborts an in-progress Git operation first and hard-resets
a non-master branch to its remote. Untracked files are preserved unless
`--clean` is explicitly supplied.

The MCT-specific `git upmaster` does **not** live here; it belongs to the course
repository.

## Provisioning SSH

Bunny enables OpenSSH for later VM provisioning, but uses systemd socket
activation (`services.openssh.startWhenNeeded = true`). Normally only
`sshd.socket` listens on port 22; the `sshd` process is started on demand for a
connection. NixOS tests this socket-activated mode directly.

Access is deliberately narrow:

```text
user                 student
password login       disabled
keyboard-interactive disabled
root login           disabled
authorized key       assets/ssh/mct-vm-setup.pub
```

The public setup key is versioned as `assets/ssh/mct-vm-setup.pub` and Nix
builds exactly that key into Bunny. The private half is never stored in the
repository; its preparation-host path comes from
`[provisioning].preparation_host_key` in `scripts/config/golden.toml` (normally
`~/.ssh/mct-vm-setup`). An ssh-agent is not required. `check-config` derives the
public key from the configured private key and verifies that it matches the
versioned key. mct-vm never creates or rotates setup keys implicitly. Because
`student` is already in `wheel` with passwordless `sudo`, later provisioning can
perform the required system and user setup over this SSH connection.

The socket can be inspected with:

```bash
systemctl status sshd.socket
```

and the actual daemon will normally exist only while a connection is active.

## Configuration and image lifecycle

The VM build and management-tool environment are separate flakes:

```bash
nix develop ./scripts
```

The management shell supplies Python and generic command-line dependencies. QEMU
and `qemu-img` intentionally come from the host so the shell does not shadow a
deliberately selected host QEMU version.

`mct-vm.py` has deliberately no command-line options. Persistent settings,
temporary selections and operational documentation live in three tracked files:

- `scripts/config/golden.toml`: architecture and name for a new Golden, provisioning and Golden preparation controls.
- `scripts/config/vms.toml`: mode, selected finalized Golden lineages, assignments and student repository/build controls.
- `scripts/config/rollout.toml`: completed export manifest(s), SSD destination, school PC target/domain and rollout controls.

Each preparation command loads only its own stage TOML. VM builds use the
finalized Golden receipt (including its bootstrap repository and trimming
decision). Export writes `<mode>.rollout.json` in each selected lineage,
with the exact completed VM set, compressed digests and private profiles.
Staging reads these manifests and the referenced SOPS assignment document
for current PC/account mappings; it does not read the upstream TOMLs or
reinterpret their selections. Student identity still has to match the VM
receipt. The Windows SSD contains only its Windows rollout configuration,
baked state and the active mode's assignment CSV, never the Golden or
VM-build TOMLs. The command line only chooses an explicit stage:

```bash
./scripts/mct-vm.py edit-assignments  # optional
./scripts/mct-vm.py check-config
./scripts/mct-vm.py build-golden
./scripts/mct-vm.py manual-golden
./scripts/mct-vm.py finalize-golden
./scripts/mct-vm.py build-vms
./scripts/mct-vm.py build-rollout-images
./scripts/mct-vm.py stage-rollout
./scripts/mct-vm.py rollout
```

Intentional rollback is explicit and destructive only for derived artifacts:

```bash
./scripts/mct-vm.py reset-golden
./scripts/mct-vm.py reset-finalized-golden
./scripts/mct-vm.py reset-vms
./scripts/mct-vm.py reset-rollout-images
```

A `reset-*` command **never rebuilds anything**. It only removes the requested
result and everything locally derived from it. Rebuilding is always done with
the normal commands above. `reset-golden` is the only reset that creates a
backup first, because the manual golden contains work that is not reproducible.

The new Golden architecture is selected in `golden.toml`; `vms.toml` selects
mode and one finalized lineage per architecture, for example
`golden = ["amd64/golden-26.11", "arm64/golden-26.11"]`. Build/export/reset
commands iterate the listed lineages. Changing the Golden build architecture
does not change these references. Host-local paths and the SSH key are
runtime settings, not baked identifiers: `[paths].vm_images_root`,
`[paths].logs_dir` and `[provisioning].preparation_host_key` may be set
independently in the two preparation configs (same defaults).
The pinned Nix flake still defines the guest configurations and their bootstrap
service; the Golden-only image output does not evaluate the VM inventory.
The school stage requires an AMD64 export manifest; private-device exports
require the appropriate additional manifest.
Each mode has a host prefix and an assignment CSV; its repository selection
is in `[deployment.<mode>]` in `vms.toml`. Assignment paths are relative to `scripts/config/`; other relative paths are
resolved relative to the repository root unless documented otherwise. The exact CSV header is
`pcname,id,course,forgejo,full_name,email,windows_user`. IDs are two-digit strings; the
hostname is the mode's prefix plus the ID. Prefix the PC field with `#` to
disable a row. Both assignment files can use
different PC mappings and Windows accounts; matching IDs must agree on identity and course.
The preparation-host assignments are SOPS-encrypted; see [assignment editing](doc/README_assignments.md).

Classroom ARM64 builds select private macOS devices; lockdown builds use
their own assignments on either architecture. Windows rollout remains AMD64.
Private devices use the columns `id,profile`; supported profiles are
`windows-amd64`, `linux-amd64` and `macos-arm64`.

Temporary run controls remain under `[run]`. `vms_include` / `vms_exclude`
select rows for `build-vms`, `build-rollout-images` and their selected reset
commands; `rollout_include` / `rollout_exclude` affect Windows rollout only; exam cleanup covers the entire original staged set plus recorded attempts.
Patterns are case-insensitive `*`/`?` globs over CSV fields and full-name words.
`check-config` deliberately checks all three configurations. It shows the current build selection
separately from the baked SSD export selection and the rollout filters applied to that
export's assignment document. Missing exports are reported as unavailable; filters
requesting unexported VMs are reported as invalid, without hashing images.

### Artifact names are the build state

Host provisioning uses Git blob identities of the VM builder, learning-path
provisioner, boot/SSH runtime and QEMU launcher. A relevant code change
invalidates a matching VM receipt even if the Nix closure and course Git
refs are unchanged. Documentation-only commits do not. Production builds
still require a clean, published NixOS-Bunny revision; dirty source is refused
rather than treated as current.

There is no second `.state` database. Final artifact pairs and their small `.build.json` provenance records are success markers;
work-in-progress files use an explicit temporary infix:

```text
golden-26.11.preparing.qcow2   disposable automatic preparation
golden-26.11.building.qcow2    prepared manual GUI work
golden-26.11.qcow2             protected, powered-off manual golden
golden-26.11.finalizing.qcow2  disposable finalization copy
golden-26.11.finalized.qcow2   source accepted by build-vms

<golden-name>/bunny00.building.qcow2  interrupted/in-progress VM build
<golden-name>/bunny00.qcow2           successfully built classroom VM
<golden-name>/sharky00.qcow2  successfully built lockdown VM

<golden-name>/bunny00.building.vmdk.zst  in-progress VMware rollout image
<golden-name>/bunny00.vmdk.zst + .sha256 committed VMware artifact
<golden-name>/bunny00.qcow2.zst + .sha256 packed private-Linux artifact
```

A normal VM build skips a complete final output only when its Golden generation,
Nix derivations, actual Git bundle refs, mode and student identity match.
The stored Bunny revision is traceability, not an independent cache key.
No old image without provenance is accepted; use a new Golden lineage. To deliberately
start that stage again, run the corresponding `reset-*` command first. Stale student `.building`, Golden `.preparing` and `.finalizing` artifacts are disposable and are recreated from their
protected source.

### Build and manually prepare the golden image

```bash
./scripts/mct-vm.py build-golden
```

Before it creates any image, `build-golden` requires the outer NixOS-Bunny
working tree to be clean and verifies that local `HEAD` exactly matches the
published `HEAD` of `[provisioning].nixos_bunny_bootstrap_repo`. The image is
built from the local flake, but the Golden VM later clones that published
repository into `/home/student/NixOS-Bunny`; those two states must therefore be
identical.

`build-golden`:

1. runs `nix build .#packages.<guest-system>.qcow2 --no-update-lock-file --no-link --json`;
2. copies the single QCOW2 build result to
   `golden-*.preparing.qcow2` using reflink/sparse copying where supported;
3. starts a headless preparation boot with provisioning SSH;
4. overlays the repositories selected by `[deployment.golden].shared` recursively, including dotfiles,
   while excluding Git management metadata (`.git`, `.gitignore`, `.gitattributes`,
   `.gitmodules`);
5. shuts down the automatic preparation boot, promotes the prepared pair, writes provenance and starts the visible VM for
   deliberate manual setup.

Run `./scripts/mct-vm.py manual-golden` on the build host while working in
the visible VM. The interactive checklist reads its tasks from
[doc/golden-manual-checklist.md](doc/golden-manual-checklist.md).
Use Up/Down to select a task, Space to toggle it, and q to quit.
Progress is not saved. The command starts a powered-off prepared Golden or reuses its running session.
The student-home overlay is maintained in the configured
`../golden-files-to-copy` working copy (its actual origin is
[BerndDonner/bunny-files-to-copy](https://github.com/BerndDonner/bunny-files-to-copy)).

Shut the VM down cleanly after completing the manual work. The `.building`
file contains the manual work until `finalize-golden` promotes it to the
protected stable name. Successful pipeline commands print the next command;
they never execute it automatically.

### Finalize without touching the manual golden

```bash
./scripts/mct-vm.py finalize-golden
```

If no stable manual golden exists yet, a powered-off
`golden-*.building.qcow2` is renamed to the stable `golden-*.qcow2` pair. From
that point on the manual golden is protected: finalization always **copies**,
never renames or modifies, the stable manual QCOW2/UEFI pair:

```text
golden-26.11.qcow2
        | COPY
        v
golden-26.11.finalizing.qcow2
        | cleanup + Chromium policy + fstrim + clean shutdown
        v
golden-26.11.finalized.qcow2
```

A failed `.finalizing` copy is disposable; a retry starts again from the
protected manual golden. A successful existing `.finalized` pair is skipped.
Use `reset-finalized-golden` to remove it deliberately while preserving the
manual source.

### Build per-student VMs

```bash
./scripts/mct-vm.py build-vms
```

For every selected VM without a final QCOW2/UEFI pair it copies the finalized golden to a
`.building` pair, provisions and validates it, shuts it down, and only then
renames the pair to the final host-specific names. A final pair therefore means the
whole VM build succeeded. A stale `.building` pair from an interrupted run is
recreated from the finalized golden.

Before provisioning missing VMs, `build-vms` requires a clean host NixOS-Bunny
checkout matching the published bootstrap HEAD and records that commit once.
In each temporary VM it fetches the existing NixOS-Bunny origin, switches to
`master`, fast-forwards to the recorded commit and verifies HEAD, even when the
Golden already contains that commit. The first rebuild uses the generic
configuration for the selected VM name. This updates the versioned system
configuration without rebuilding or modifying the protected Golden. A Golden
with a dirty or incompatible checkout fails rather than silently discarding
changes. Later manual Git operations can use the normal tracking branch.
Finished VM pairs require matching provenance; reset them explicitly if inputs changed. PC and Windows account assignments do not invalidate VM builds.

For classroom mode, `build-vms` uses the primary course repository selected by
`[deployment.classroom]` and the assignment row's class. It creates a local Git bundle
from the committed refs and configures Forgejo as the only final remote. A dirty
index/worktree is allowed: `build-vms` prints a warning and excludes uncommitted
and untracked changes from the bundle. No GitHub bootstrap is involved for the
course repository itself. For each
student VM, the personal branch is configured locally with `origin` and the
same-named remote branch as its upstream metadata. This does not contact Forgejo
during image creation. If the remote student branch already exists, normal
`git pull`/`git push` work immediately. If it does not exist yet, the first
`git push` creates it.
The classroom setup script is required. Existing student branches are restored
from the bundle before running it.

For lockdown, the primary source is selected from `[deployment.lockdown]`
(e.g. `I3A = ["SA1_I3A"]`). Each source must be a clean local Git
repository with a named current branch when `build-vms` runs. All refs are
bundled. The exam repository is copied into the VM and configured with its
personal Forgejo HTTPS origin. Local branches and tags are restored; each
exam branch is configured to push to the same-named branch on origin. The
remote need not exist during the build; see
[Forgejo exam repositories](#create-per-student-forgejo-exam-repositories)
for the shared naming convention. The optional `_config/setup.sh` runs after
checkout. The classroom setup also links the course's Donner Arduino library into
`~/Documents/Arduino/libraries/Donner` (or its explicit sketchbook override).
This library setup is separate from the native host-compiler patches.
Both modes update `~/MCT.code-workspace`. Resets use fully qualified
`refs/heads/<branch>` because a student branch name may also be the name of
a tracked directory.

The first rebuild targets `sharkyXX-prepare` with hostname `sharkyXX`.
After repository provisioning, the last SSH session switches to the
final `sharkyXX` configuration, enables the firewall, removes older
generations and boot entries, validates the final state and powers off.

### Login and teacher administration

Both Bunny and Sharky use the initial local login `student` / `mct`.
Automatic login is disabled. Students may change their own login password with
`passwd`; a change is not mandatory. KWallet unlocks via SDDM PAM when its
password matches the login password. After changing the login password, update
the KWallet password too if necessary. Git uses the libsecret credential helper.

Bunny retains passwordless sudo. In the final Sharky generation `student` is
not a member of `wheel`. Sudo permits administrative commands as root, but
authenticates against the separate root password, not the student's password.
Sudo authentication is not cached.

`build-vms` prompts once for the shared teacher-only root password and its
confirmation before building any pending exam VMs. It must not be `mct`.
The password is set at finalization, without changing the student's password;
it is not stored in Git, configuration, the Nix store or build logs. When
resuming a partial build, use the same root password; completed images are
not changed. Never disclose this password to students: it grants full root
access.

### Teacher-only emergency repairs

Normal exam submission is Git over HTTPS. If repairs are needed, the teacher
should authenticate personally from a trusted console, not an untrusted
student-controlled shell. For example, the teacher can stop the firewall for
fallback submission with:

```bash
sudo /run/current-system/sw/bin/systemctl stop mct-exam-firewall.service
```

This intentionally flushes the lockdown nftables ruleset and opens the network.
Restart the firewall after repairs if the exam is continuing:

```bash
sudo /run/current-system/sw/bin/systemctl start mct-exam-firewall.service
```

A reboot also starts the firewall again. Close any privileged shell before
returning control to the student. SSH root and password login remain disabled.

Rebuild existing Sharky images (`reset-vms` then `build-vms` in lockdown
mode) to apply the new password and sudo policy. The Golden image need not be
rebuilt.

### Create per-student Forgejo exam repositories

Forgejo host and exam owner are configured once in the same `vms.toml` used
by `mct-vm` and `forgejo-exam`:

```toml
[forgejo]
host = "forgejo.meisterk.de"
exam_owner = "donner"
```

`create-repos` creates private, empty per-student repositories as placeholders
for an upcoming exam. No initial commit or exam content is uploaded and no
student access is granted. The concrete tasks and Git history are determined
by the local exam source, not by the remote placeholder. The two can be created
in either order; neither requires the other to exist yet. Existing private
repositories with administrative access are left unchanged, not emptied or
reinitialized.

The VM builder and Forgejo administration use the same primary exam registry
entry and its explicit `guest.origin` template. For example
`https://forgejo.meisterk.de/donner/SA1_I3A_{student}.git` yields
`SA1_I3A_<login>` for each active assignment row. Only `build-vms` needs the
clean local source repository. The same empty placeholder can receive a
different version of an exam; once it contains commits, ordinary Git history
compatibility rules apply.

For the planned 15 January 2027 joint exam (1. Schulaufgabe E3A / 1. Nachtermin I3A),
once the actual exam is ready, add:

```toml
[repositories.SA1_E3A-SA1N_I3A]
path = "../SA1_E3A-SA1N_I3A"
guest = { method = "git", origin = "https://forgejo.meisterk.de/donner/SA1_E3A-SA1N_I3A_{student}.git", checkout = "source-branch" }
```

Then replace the lockdown class assignments in the deployment table:

```toml
[deployment.lockdown]
shared = ["MCT-Lernpfad"]
I3A = ["SA1_E3A-SA1N_I3A"]
E3A = ["SA1_E3A-SA1N_I3A"]
```

Keep each student's real class, stable ID and Forgejo login in the assignment
CSV; only actual exam participants are active. Both classes use one source,
with separate private repositories per login. Review PC mappings (including
the two I3A make-up students) and use `create-repos --dry-run` before making
placeholders. No January exam repository or assignment is created by the
26.11 update itself. No extra exam-session IDs or image archive are required.

On the teacher's preparation host, enter the management DevShell to load
`FORGEJO_TOKEN` from the central SOPS secret set `forgejo` in NixOS-Config.
The token is for teacher-side administration only, not for the rollout SSD or
student VMs. Outside the DevShell, an explicitly supplied `FORGEJO_TOKEN` or
the hidden token prompt can be used.

```bash
nix develop ./scripts
./scripts/forgejo-exam.py create-repos
./scripts/forgejo-exam.py grant -i
./scripts/forgejo-exam.py revoke -i
```

Use `grant` when students should be allowed to access their personal remote
repositories: it grants collaborator write access. It does not unlock or
change the exam content already present locally in Sharky. Students submit
with ordinary `git add`, `git commit` and `git push`; the first push to the
empty remote creates the branch and uploads the committed exam history.
`revoke` removes collaborator access without deleting the submitted work or
changing the local repository.

All commands accept `-i` to confirm each pending action with one key
(Y/y/space/Enter accept, another regular key skips) and `--dry-run` for
a candidate preview without API requests. Without `-i`, all pending actions
for the active lockdown assignment rows are performed; teacher rows are
skipped. Grant and revoke skip missing repositories and use the actual
collaborator state. Errors are reported per student and summarized with a
nonzero exit status.

The lockdown firewall permits DNS/NTP plus only the configured exam services:
`ai.donner-lab.org:11434` and `${forgejo.host}:443`. The service resolves all
current IPv4/IPv6 addresses at startup independently of the locally configured
address families (`getent --no-addrconfig ahosts`). IPv4-mapped IPv6 results
are normalized to IPv4 before installing exact address/port rules. A failed
resolution leaves that endpoint blocked rather than opening the network.

### Shared learning path

Both VM modes currently select MCT-Lernpfad in their own `shared` lists.
On kitty/tracy use the canonical GitHub checkout `../MCT-Lernpfad` and
its normal GitHub origin. Forgejo creates and updates its server-side mirror;
there is no reason to add another remote to the teacher's GitHub checkout.
The VM receives only the explicitly configured Forgejo HTTPS origin and
tracks `master`. The local working tree must be clean; the bundle uses the
configured branch, not necessarily the teacher's current branch. A teacher-side
`git ls-remote` preflight checks that the bundle's exact branch commit matches
the published mirror (publish and wait for Forgejo synchronization on mismatch).
No teacher Git credentials or GitHub remote for the learning path are copied.

`build-vms` transfers the Git bundle, builds the native viewer and retains its
output and locked flake inputs as GC roots. It also checks that a new commit
changing only Markdown resolves to the same viewer without downloads or builds.
This happens before Sharky's final firewall switch. A failed check prevents
the VM from being marked complete.

In either VM:

```bash
cd ~/MCT-Lernpfad
git pull
nix run
```

The mirror must allow the student's read access. The mirror check verifies
the published commit, not the individual student's permission.
Content-only updates are supported; changes to `app/`, `flake.nix`, or
`flake.lock` may require a new build, which is not supported during lockdown.
The real graphical launch and pull under the active firewall must be checked
on a test VM.

### Build rollout images

```bash
./scripts/mct-vm.py build-rollout-images
```

For each selected finished QCOW2 this creates the compressed VMware VMDK artifact
`.vmdk.zst` plus its `.sha256` sidecar. On amd64, VMs with a `linux-amd64`
private-device profile additionally get a directly compressed `.qcow2.zst` plus
sidecar. ARM64 classroom builds contain only the `macos-arm64` students and
therefore produce their Fusion VMDKs. The checksum always belongs to the packed
`.zst` file.

The temporary VMDK is removed after successful compression.

### Reset semantics

- `reset-rollout-images`: selected VMs only; removes VMDK/ZST/SHA and temporary
  rollout files. Finished QCOW2/UEFI images remain.
- `reset-vms`: selected VMs only; removes their final/in-progress VM images and
  rollout artifacts. The finalized golden remains.
- `reset-finalized-golden`: keeps the protected manual golden, removes
  `.finalizing`/`.finalized` and all locally derived classroom/lockdown VM and
  rollout artifacts.
- `reset-golden`: backs up any stable/in-progress manual golden under
  `<vm_images_root>/<arch>/backups/<golden-stem>/<timestamp>/`, removes finalized and all downstream
  local artifacts, and leaves rebuilding to a later `build-golden` command.

Reset commands do not delete already staged SSD contents or touch remote school
PCs. After rebuilding upstream artifacts, run `stage-rollout` and `rollout`
again as appropriate.

### Stage and deploy

```bash
./scripts/mct-vm.py stage-rollout
./scripts/mct-vm.py rollout
```

`stage-rollout` verifies every selected school image/sidecar pair and rebuilds the
staged SSD. Set `[rollout].sources` to the completed export manifests, e.g.
`["~/VirtualMashines/amd64/golden-26.11/classroom.rollout.json"]` (add
the ARM64 classroom manifest for private ARM64 devices; use
`lockdown.rollout.json` for an exam).
Set `[rollout].mount_point` to the actual mount point of the SSD and
`staging_dir` to a dedicated directory below it (relative to the mount point
or absolute). Staging refuses an unmounted SSD or a destination outside the
mount, including in dry-run mode; the mount is rechecked before the free-space
check after image verification. `check-config` reports a missing mount as a warning.
School artifacts are copied from the AMD64 manifest's directory to
`<staging_dir>/images/`. The SSD's root `images/` contains exactly the
school VMs selected when the export ran, not the current build filters.
`rollout` derives this directory from the staged deployment tree.
For classroom mode it also creates a fully self-contained `private/` area from
the baked private profiles for the same selected students: private Windows uses VMDK.ZST, private Linux uses
QCOW2.ZST and Apple-Silicon macOS uses ARM64 VMDK.ZST. Duplicate VMDKs between
the school and private areas are intentional. Student `INFO.txt` files point to
the correct image. The atomically published `scripts/config/rollout-state.json` records the exact staged school VM set and is the single completion marker.
`rollout_include` / `rollout_exclude` may select any subset of that set; requests
for unstaged VMs fail before deployment. Only deployment files are copied;
unexpected entries in the staging root or
image directory are rejected. Use a clean dedicated directory. `rollout` itself remains amd64 Windows
school deployment only.

On the Windows teacher PC:

```text
python scripts\mct-vm.py rollout
```

After confirmed exam submission, use `cleanup-rollout` from the original staged
SSD to remove all staged and attempted lockdown deployments (first set `run.dry_run = true`).
For prerequisites, verification details and the deletion procedure, see
[doc/README_rollout.md](doc/README_rollout.md).

## First-boot bootstrap of NixOS-Bunny

The NixOS-Bunny configuration repository is cloned automatically on first boot:

```text
https://github.com/BerndDonner/NixOS-Bunny.git
    -> /home/student/NixOS-Bunny
```

After a successful clone, `/etc/nixos` is replaced by a symlink to that working
copy. Use an explicit architecture-qualified flake selector for rebuilds,
for example `sudo nixos-rebuild switch --flake .#golden-amd64` from the checkout. An existing clone is never
automatically pulled or modified; the golden image remains a reviewed snapshot.

The service can be inspected or retried with:

```bash
systemctl status mct-bootstrap-nixos-bunny.service
sudo systemctl restart mct-bootstrap-nixos-bunny.service
```

## Main files

- `scripts/config/{golden,vms,rollout}.toml` — stage-specific configuration
- `flake.nix` — NixOS configurations
- `modules/mct-vm.nix` — system/desktop/VM configuration
- `modules/home/student.nix` — Home Manager entry point for `student`
- `modules/home/modules/git.nix` — global Git defaults and recovery aliases
- `[repositories]` / `[deployment]` — local inventory, guest origins and mode/class selections
- `scripts/mct_vm/golden.py` — golden build/finalization and protected-copy lifecycle
- `scripts/mct_vm/vm_build.py` — atomic per-VM classroom/lockdown builds
- `scripts/mct_vm/artifacts.py` — final/temporary VM artifact names and checksum sidecars
- `scripts/mct_vm/reset.py` — explicit artifact rollback without automatic rebuilding
- `scripts/mct_vm/stage.py` — verified self-contained rollout-SSD staging
- `scripts/mct-vm.py` — single entry point for image preparation and rollout
- `scripts/flake.nix` — separate development shell for the management tools
- `scripts/config/rollout-bunny.sops.csv`, `scripts/config/rollout-sharky.sops.csv` — encrypted assignment inputs

## Current rollout format

Only the current image and staging formats are supported. Keep each rollout
in its own SSD directory. Old installations can be retired using the scripts
saved with their original rollout; new media do not include legacy cleanup
or migration tools. Current cleanup, interrupted-build recovery and safety
checks remain supported.

## Image Build (Repart, AMD64 and ARM64)

Both architectures use the same `modules/repart-image.nix` builder, with
NixOS' `image.repart` running natively on the existing x86_64 build host.
The guest architecture determines the NixOS closure, kernel/initrd and UEFI
fallback executable (BOOTX64.EFI or BOOTAA64.EFI). There is no Disko,
qemu-efi/cptofs builder or installer VM. The ARM64 closure may still need
binfmt for target-side builds; this is not desktop cross-compilation.

Repart creates a 512 MiB ESP (`ESP`) and an ext4 root (`nixos`) at
`[images].disk_size_gib`, then converts RAW to a single sparse QCOW2 in the
same derivation. `build-golden` checks the resulting capacity and rejects
a mismatch instead of resizing. The rollout formats and NixOS-Config remain
unchanged.

Due to [nixpkgs #508743](https://github.com/NixOS/nixpkgs/issues/508743), the
root partition includes `/nix-path-registration`. On the first boot,
`mct-repart-first-boot.service` imports the store database, creates the
system profile and installs ordinary generation-based systemd-boot. It
deletes the manifest only after exactly one regular entry selects the
current system and no bootstrap entry or UKI remains. A retry reuses an
already correct system profile. `build-golden` checks the same invariants
on both architectures before the SSH provisioning overlay. Already
installed images without the manifest skip the service, including old
Disko/qemu-efi images.

The workaround is local to Bunny, not a nixpkgs patch. The upstream fix
must cover store registration **and** an equivalent initial generation-based
boot setup before the entire local initialization can be removed.

### Build and evaluate either architecture

Both image package sets are always exposed, even when `workflow.arch`
selects just one active provisioning workflow:

```sh
nix run --no-update-lock-file .#smoke-test
nix build --no-update-lock-file .#packages.x86_64-linux.qcow2
nix build --no-update-lock-file .#packages.aarch64-linux.qcow2
```

The smoke test evaluates Golden, Bunny and Sharky for both architectures in
one Nix evaluation and checks that all image derivations assemble natively
on x86_64. It does not build or boot any images. Use explicit package paths
for images; the shorthand `.#qcow2` resolves for the calling system, not the
workflow setting. Guest rebuilds use architecture-qualified `nixosConfigurations` selectors; unqualified selectors abort with a hint.

### Automated VM lifecycle smoke test

Run this from the repository root on kitty/tracy, with `workflow.arch = "amd64"`
for fast KVM testing (set `"arm64"` explicitly for QEMU/ARM):

```sh
./scripts/mct-vm.py vm-smoke-test
```

This separate command uses the configured preparation SSH key, Nix,
qemu-img and the existing QEMU runner. It does not need student assignments,
a published Git HEAD or manually prepared Golden. It obtains the exact Nix
flake source snapshot using `nix flake archive` (including tracked local
config changes), builds the selected Golden image with unchanged lock pins,
and creates a disposable
QCOW2 overlay with private UEFI variable state. The original image is
read-only and rooted until the test finishes. All VM steps are automated:

1. First boot: store registration, valid profile/closure, regular boot entry,
   EFI permissions, architecture, root/ESP filesystems, Home Manager and unit health.
2. Cold boot: confirm the one-time service is inactive; transfer the same
   pinned source snapshot over SSH and run a real `nixos-rebuild switch` to
   the existing generic classroom host (e.g. bunny00), creating generation 2.
3. Cold boot generation 2: delete old generations, regenerate boot entries,
   run garbage collection and verify the current closure.
4. Cold boot after GC: one boot entry selects the new system, with working
   Home Manager and no failed units; power off.

The rebuild may need network access for the locked inputs and substitutions;
the normal first-boot GitHub bootstrap also runs. The test does not depend on
that clone matching the experimental checkout. `run.dry_run` previews
without creating files or starting a VM. The test uses the same localhost
SSH port 2222 as provisioning, so no other preparation VM may be running.
The temporary overlay, base out-link and UEFI state are removed on success
or failure, even if `keep_failed_vm_running` is set for production builds.
QEMU logs remain under `[paths].logs_dir`; guest diagnostics appear on failure.
This is not a full classroom/exam deployment or a USB/GUI test.

### Validation status

On 2026-12-27, with the locked NixOS 26.11 inputs (nixpkgs `a70507a`,
systemd 262.2), the preceding ARM-only Repart implementation was built
on kitty and verified under QEMU: successful first boot and Home Manager,
regular reboot, rebuild and generation 2 boot, ESP umask=0077, generation
cleanup, garbage collection, closure verification and a final boot with
one regular boot entry and no failed units. Both architecture smoke tests
passed at that time (AMD64 still used qemu-efi).

The subsequent common Repart builder passed evaluation of **all six image
derivations** on 2026-12-27. Both architecture-specific automated lifecycle
tests then passed on kitty at code revision `e0b4737` (ARM64 with the local
`workflow.arch` setting changed). Each built a 64 GiB logical-capacity QCOW2
image and completed all four boots, Nix store registration, Home Manager,
the regular reboot with the first-boot service inactive, the real rebuild
from Golden to bunny00, old-generation cleanup, garbage collection, closure
checks and the final cold boot of generation 2. No failed systemd units
were reported on either architecture.

| Architecture | Automated lifecycle | Elapsed time |
| --- | --- | --- |
| AMD64 | Passed | 3 min 18 s (including the Git pull) |
| ARM64 under QEMU emulation | Passed | 10 min 19 s |

The `bootctl` version string warning was non-fatal on both architectures.
For future relevant changes prefer these automated tests over manual single
steps. These results validate the disposable image lifecycle, not deployment.
The real Golden provisioning, Bunny/Sharky pilot workflow, native ARM64 and
Arduino/VS Code runtime tests remain open. See [acceptance checks](doc/TODO).
Use separate Golden filenames for pilots; keep existing images and avoid
production resets.

## Native VS Code and NixOS 26.11

All Bunny and Sharky configurations, including the preparation configuration,
use the same 26.11 nixpkgs and Home Manager pins. The existing `system.stateVersion`
and `home.stateVersion` remain 26.05 deliberately, preserving compatibility
defaults. Both architectures use the shared Repart image path; the new
common implementation remains to be boot-tested, as described above.

The VM uses native `pkgs.vscode` on AMD64 and ARM64, not `vscode-fhs`.
`modules/native-arduino-vscode.nix` wraps `code` and the KDE desktop
launchers. Each launch runs the system-provided `mct-patch-serial-monitor`
and `mct-patch-avr` with the VM's own Nixpkgs libraries:

- AVR: patch only dynamic host executables downloaded with Arduino AVR-GCC,
  setting their Nix glibc interpreter/RPATH and checking the ATmega328P
  compiler preprocessing probe. This enables direct compiler use by
  IntelliSense.
- Serial Monitor: patch matching-architecture, non-musl Node bindings
  inside the user-installed extension to find Nix `libstdc++.so.6`.
- Both root their runtime dependencies against garbage collection. No
  FHS container, global LD_LIBRARY_PATH or private NixOS-Config input is needed.

The launch hook runs before the editor starts, not after an extension/board
download within an already running editor. Close all VS Code windows/processes
after first installation or upgrades and restart via KDE or `code`. The
latest launch diagnostic is
`${XDG_STATE_HOME:-$HOME/.local/state}/mct/vscode-patches.log`.
Patcher failures are logged and do not prevent VS Code from opening. To
diagnose manually from Konsole:

```sh
arduino-cli config get directories.data
mct-patch-avr
mct-patch-serial-monitor
cat ~/.local/state/mct/vscode-patches.log
```

If Maker Workshop uses a different data directory, inspect its CLI/board
configuration and run `MCT_AVR_DATA_DIR=/actual/path mct-patch-avr` with the
actual directory; the default CLI path is not a discovery mechanism for
arbitrary alternative extension configurations. Prefer matching CLI data
directories. Test actual IntelliSense, compile, USB upload and serial output
in a fresh Golden. ARM64 is explicitly a most-likely, untested runtime path.
See [the manual checklist](doc/golden-manual-checklist.md).

## Tests

Run `python3 -m unittest discover -s tests` from the repository root with Git,
Bash and jq installed. Local tests do not replace the real VM acceptance checks
in [doc/TODO](doc/TODO).
