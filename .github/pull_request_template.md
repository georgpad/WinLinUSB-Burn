## Summary
<!-- Describe what this PR changes and why. Use a Conventional Commit title (feat:, fix:, docs:, etc.); use ! or BREAKING CHANGE for a major change. -->

## Affected Components
- [ ] `winlinusb_burn/gui/` (desktop interface and background workers)
- [ ] `winlinusb_burn/core/` (ISO inspection, device handling, or USB writing)
- [ ] `winlinusb_burn/helper.py` (privileged helper / authorization protocol)
- [ ] `winlinusb_burn/cli.py` (command-line interface)
- [ ] `packaging/` (Debian package, AppImage, dependencies, or licenses)
- [ ] `.github/`, docs, or project metadata

## Release Impact
<!-- Select the expected impact for reviewers. Automation derives the actual bump from Conventional Commits merged into main, not these checkboxes. -->
- [ ] No release needed
- [ ] Patch-level fix or packaging update
- [ ] Minor feature
- [ ] Major or breaking change

## Security Review
- [ ] No security impact.
- [ ] If this changes USB/device writes or the privileged helper, authorization and target-device validation are preserved.
- [ ] If this changes ISO parsing/extraction or downloads, untrusted inputs and external data are handled safely.
- [ ] No credentials, secrets, or private user data are included in code, logs, or screenshots.

Security impact and mitigations (or `None`):

## Verification
- [ ] Relevant automated checks/tests pass (list commands below).
- [ ] Manually tested the affected GUI or CLI behavior, if applicable.
- [ ] Built the affected package(s), if packaging changed.

Commands / manual checks:

## Breaking Changes / User Notes
<!-- Note changed behavior, required tools, data loss risk, or migration steps (or "None"). -->
None
