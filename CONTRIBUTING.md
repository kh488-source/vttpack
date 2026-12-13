# Working on VTTPack

Focus changes on repeatable map packaging, not automation of a platform
account. The CLI is the supported interface. Internal Python helpers can
change between versions.

## Report a problem

Include a short title, version (`python -m vttpack --version`), OS, Python
and Pillow versions, redacted command, expected and actual behavior, exit
code and a small synthetic example. For printing, add paper, margin,
overlap, viewer, scale setting, expected measurement and measured result.
For sensitive issues follow [SECURITY.md](SECURITY.md). Do not upload a
campaign, player data, commercial artwork or a raw application log.

## Make a change

1. Reproduce the behavior with Tidegate or a smaller generated fixture.
2. Add a focused unittest. Preserve the no-replace contract; test the failure
   path as well as successful builds. Use a new destination for each run.
3. Run `python -m unittest discover -s tests -v`. For packaging or print
   changes, also run [the wheel and render checks](docs/verification.md).
4. Explain the user-visible change and any platform limitations. Keep archive
   paths stable and version manifest changes deliberately. Include provenance
   for any new code or fixture and identify AI-assisted work. Offer only
   material you have the authority to contribute.

## Maintenance baseline

Keep a single supported CLI line. Review reports for data loss, changed
geometry or incorrect physical scale first. Reproduce before changing a
preset. Check Pillow updates against the reference sample and rendered PDFs,
not just a byte digest from a different codec build. Before any release,
review the file inventory and rights, run the checks on a fresh source tree,
read the changelog and verify the final archive. Recheck platform-specific
claims only if and when evidence is available. This is a checklist, not a
promise of a release schedule or ongoing support.
