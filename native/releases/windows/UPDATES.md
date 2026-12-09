# Windows automatic updates

Windows releases belong to `sam-sharps/melee-stage-builder-desktop`. While that repository is private, players need read access to it and a GitHub account authorized to download its releases. When it becomes public, the same repository and signing key serve anonymous downloads. The repository and public verification key used to build the launcher are in [update-trust.json](update-trust.json).

For automatic updates from the private repository, accept the repository invitation, install the standard Windows GitHub CLI, and run `gh auth login --hostname github.com` once with that account. The updater can also use an existing Git Credential Manager login for GitHub or a `GH_TOKEN` or `GITHUB_TOKEN` with read access to the repository’s contents. A browser login lets you download the installer from the website. The desktop updater uses the credentials available to your Windows account. [Download GitHub CLI](https://cli.github.com/)

The website’s Windows download button can point to `https://github.com/sam-sharps/melee-stage-builder-desktop/releases/latest/download/Melee-Stage-Builder-Setup.exe`. In a browser this link requires the player to be signed into an account with repository access while the repository is private. [GitHub release links](https://docs.github.com/en/repositories/releasing-projects-on-github/linking-to-releases)

## Prepare a release

1. Increase the four-part numeric installer version in `native/stage_builder/windows/release-version.txt`. A packaging-only update can keep the same game and netplay protocol.
2. Build the production Windows Studio player and its installer. Preserve the Setup EXE under the exact filename in the adjacent installer JSON receipt. See the [installer build guide](../../README.md).
3. On the release Mac, run the commands below with the paths to those two files and a fresh output directory.

```sh
uv run python native/releases/windows/update_feed.py prepare \
  --installer "$setup" --receipt "$receipt" \
  --key ~/.config/melee-stage-builder/windows-update-signing.pem \
  --output-dir "$release_dir"
uv run python native/releases/windows/update_feed.py verify --directory "$release_dir"
```

The output includes the installer, `windows-update.json` and `windows-update.sig`. The signature covers the exact manifest bytes. The manifest identifies the product, platform, channel, numeric version, versioned Git tag, asset name, size and SHA-256 of the installer. Verification uses the app’s pinned 3072-bit RSA public key with PKCS#1 v1.5 and SHA-256. The private key stays on the release machine. Keep a protected backup of that identity so future releases can update existing installations. Replacing the public key directly in a new installer leaves earlier installations trusting the original key. A planned key rotation needs a transition release signed by the existing key.

## Publish

Upload all three files to the repository in the trust file under the tag in the signed manifest, for example `v0.2.0.18-windows`. Mark that release as **Latest** when it should roll out. Drafts and releases marked **pre-release** stay outside this channel. A game named “preview” can ship to the update channel by marking its GitHub release as a regular release. Use a new version and tag for each update. Pushing another build under an already installed version leaves those players on their current build.

```sh
gh release create "$tag" --repo "$repository" --latest \
  --title "Melee Stage Builder $version for Windows" --notes-file "$notes" \
  "$release_dir/Melee-Stage-Builder-Setup.exe" \
  "$release_dir/windows-update.json" "$release_dir/windows-update.sig"
```

A clean release folder contains exactly those three assets. Game images, player asset packs, build receipts and private signing material remain outside it. To check a published release, download its three assets to a new directory and run the same `verify` command there. [GitHub CLI release creation](https://cli.github.com/manual/gh_release_create)
