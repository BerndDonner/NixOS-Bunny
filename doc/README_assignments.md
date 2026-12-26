# Assignment documents

On the NixOS preparation host the authoritative files are
`scripts/config/rollout-bunny.sops.csv` and `rollout-sharky.sops.csv`.
Enter `nix develop ./scripts` and run `./scripts/mct-vm.py edit-assignments`
for the active workflow mode. SOPS uses `SOPS_EDITOR`, then `VISUAL`, then
`EDITOR`, then its own fallback. Close the editor to save encrypted changes.
The `.sops.csv` suffix keeps CSV syntax highlighting in editors when SOPS
creates its temporary plaintext edit file. Explicit binary SOPS input/output
is used; the encrypted document itself is not CSV.
No automatic shell exit hook or separate plaintext working copy is used.
Commit the encrypted change before building. `check-config` validates both
lists, including matching IDs. The exact CSV header is
`pcname,id,course,forgejo,full_name,email,windows_user`.
The Windows login is the domain sAMAccountName (without the domain prefix);
it and the PC name are required for school staging/rollout, not for private-device
builds. `check-config` checks their syntax and warns about missing mappings;
the real SID is resolved on Windows.

The `course` value selects the matching class key in
`[deployment.classroom]` or `[deployment.lockdown]` of config.toml.
For a shared exam, keep each participant's actual class and ID; map both
classes to the same registered exam source. Do not assign a make-up student
to a different class merely to select the same repository. Review active rows
and distinct PC mappings for the exam seating. `forgejo-exam.py` manages
all active lockdown rows (excluding the teacher), independent of build selectors.

## One-time initialization (on kitty or tracy)

If the two encrypted files do not exist yet, recover the original lists from
Git history or use the prepared private CSVs. Add the Windows login column and
review the account assignments. From the repository root, in the management
DevShell, encrypt with both existing public age recipients in `.sops.yaml`:

```bash
# Replace /private/path with the location of your reviewed plaintext CSVs.
# Write to a temporary output; do not overwrite existing encrypted files.
for mode in bunny sharky; do
    dest="scripts/config/rollout-$mode.sops.csv"
    test ! -e "$dest" || { echo "Already exists: $dest"; break; }
    tmp=$(mktemp) || break
    if sops encrypt --input-type binary --output-type binary \
        --filename-override "$dest" "/private/path/rollout-$mode.csv" > "$tmp"; then
        mv "$tmp" "$dest"
    else
        rm -f "$tmp"
        break
    fi
done
```

Run `check-config` and verify decryption/editing with your existing age key.
Then add and commit **only the encrypted files**. The private key must never be
copied to the SSD, Git repository, or guest. Keep the private plaintext input
only as long as needed for this initialization.

`stage-rollout` decrypts the two lists into the private rollout SSD and adjusts
only its copied `config.toml`. The Windows PC does not need SOPS or age. The
separate legacy cleanup utility uses those staged plaintext lists too.

Removing the old CSV and generated host files from the current tree does not
remove their contents from historical Git commits, clones or older images.
History cleanup is a separate operation.
