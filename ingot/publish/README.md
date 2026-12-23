# Publishing Ingot to KiCad

KiCad's Plugin and Content Manager lists the packages in
<https://gitlab.com/kicad/addons/metadata>. That repository stores only a
`metadata.json` and an icon. The plugin zip itself is downloaded from this
repository's GitHub releases. The full rules are at
<https://dev-docs.kicad.org/en/addons/>.

Only the IPC package (KiCad 9 and later) is submitted. The SWIG package for
KiCad 7 and 8 is attached to the GitHub release for manual installation.

## First submission

1. **Test the zip in KiCad.** Run `python3 ingot/build.py`. In KiCad 9 or later,
   open *Plugin and Content Manager > Install from File...* and choose the IPC zip
   in `ingot/dist/`. Turn on the API in *Preferences > Plugins*, restart KiCad,
   open a board in the PCB Editor and press the toolbar button.
2. **Release it.** `git tag ingot-v1.4.0 && git push origin ingot-v1.4.0`.
   The *Release Ingot* workflow builds the zips and creates the GitHub release.
   Do not replace the zip afterwards: KiCad checks its SHA-256.
3. **Fork the metadata repository.** Sign in to GitLab and fork
   <https://gitlab.com/kicad/addons/metadata>.
4. **Add the files.** Download `kicad-submission.zip` from the GitHub release.
   In your fork, create a branch (not `main`, or some checks will not work) and
   copy the `packages/com.github.krishnawa.ingot` folder into its `packages` folder.
5. **Check the pipeline.** GitLab validates the files when you push. The `build`
   job log has a link to a temporary repository. Add it in KiCad under
   *Plugin and Content Manager > Manage...* and install Ingot from there.
6. **Open the merge request** against `kicad/addons/metadata`, and answer any
   questions from the KiCad team. After the merge, the plugin can take up to a
   day to appear in KiCad.

## Updates

Raise the version in the package metadata, push a new tag, then add the new
version to the published file instead of replacing it:

```bash
python3 ingot/publish/prepare_submission.py NEW_IPC_ZIP \
  --url https://github.com/Krishnawa/FORGE/releases/download/TAG/NEW_IPC_ZIP_NAME \
  --previous path/to/metadata/packages/com.github.krishnawa.ingot/metadata.json
```

Copy the result into your fork and open another merge request.
