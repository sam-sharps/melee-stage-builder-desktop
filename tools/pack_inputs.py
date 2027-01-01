"""Acquire pinned originals from their source, and decode known donor patches as data."""
from __future__ import annotations

from contextlib import contextmanager
from html.parser import HTMLParser
from http.client import HTTPException, IncompleteRead, responses
import hashlib
import ipaddress
import os
import ssl
import socket
import sys
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

if __package__:
    from . import assets
else:
    import assets

AKANEIA_ART_COMMIT = "dc1b405add7fbefc4140b5226bf4f087b16bad73"
# Byte-identical source artwork in akaneia/akaneia-build, verified against the installed profile.
AKANEIA_STAGE_ICONS = {
    "delfino_plaza": 95, "fichina": 76, "gamecube": 80, "hyrule_castle_64": 90,
    "metal_cavern": 64, "peachs_castle_64": 88, "planet_zebes_64": 60,
    "saffron_city_64": 58, "sector_z": 96, "village": 92,
}


# These original documents and images have the same bytes as a profile row.
# Today's live WordPress/BLANKFIELD pages differ from the preserved captures.
MANGO_EVIDENCE = {
    "giygas-destination/original-release-2009.html": (
        "original_release_evidence", "https://web.archive.org/web/20090905025142id_/http://stacksmash.cultnet.net/?p=7853"),
    "music/battle-with-red--artist-page.html": ("battle_with_red_page_capture", None),
    "yoshis-story/original-release-2010.html": ("neon_yoshi_page_capture", None),
}
MANGO_EVIDENCE_DIR = "stage-editor/external-stages/mango_2010/evidence/"
LOCAL_MANGO_PAGES = tuple(path for path, (_, url) in MANGO_EVIDENCE.items() if url is None)


def auxiliary_original(row):
    path = row["path"]
    prefix = MANGO_EVIDENCE_DIR
    if path.startswith(prefix) and path[len(prefix):] in MANGO_EVIDENCE:
        relative = path[len(prefix):]
        identity, url = MANGO_EVIDENCE[relative]
        destination = f"evidence/mango_2010/{relative}"
    elif path == "stage-editor/character-skins/falcon_goku/portrait.png":
        identity = "goku_character_portrait"
        url = "https://assets.textures.gg/packs/pMBzPpGuFZbvF_lzgHqGY/mods/uE6dHSKEOILDmhb0b7NGa/csp_PlCaNr.png"
        destination = "art/animelee_dbz_costumes/csp_PlCaNr.png"
    else:
        parts = Path(path).parts
        if len(parts) != 5 or parts[:3] != ("stage-editor", "external-stages", "akaneia") or parts[-1] != "icon.png":
            return None
        stage = parts[3]
        if stage not in AKANEIA_STAGE_ICONS:
            return None
        identity = stage + "_icon"
        filename = f"icon_{AKANEIA_STAGE_ICONS[stage]:03}.png"
        url = f"https://raw.githubusercontent.com/akaneia/akaneia-build/{AKANEIA_ART_COMMIT}/assets/sss/{filename}"
        destination = f"art/akaneia/{AKANEIA_ART_COMMIT}/{filename}"
    acquisition = {"mode": "manual", "urls": [url]} if url else {
        "mode": "user_supplied", "reason": f"supply the original archived page {path} with --input-dir"}
    return {"id": identity, "size": row["size"], "hashes": {"sha256": row["sha256"]},
            "vault_path": destination, "acquisition": acquisition}


class DownloadButton(HTMLParser):
    def __init__(self):
        super().__init__()
        self.url = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and attrs.get("id") == "downloadButton":
            self.url = attrs.get("href")


def open_url(url):
    if urllib.parse.urlsplit(url).scheme != "https":
        raise ValueError("Content URL must use HTTPS")
    request = urllib.request.Request(url, headers={"User-Agent": "MeleeStageBuilder/1.0"})
    response = urllib.request.urlopen(request, timeout=30)
    if urllib.parse.urlsplit(response.geturl()).scheme != "https":
        response.close()
        raise ValueError("Download redirected outside HTTPS")
    return response


def validate_patch_url(url, allow_loopback=True):
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname
    if not host or parsed.username is not None or parsed.password is not None:
        raise ValueError("Terminal patch URL requires a host and no credentials")
    if parsed.scheme == "https":
        return
    if parsed.scheme == "http" and allow_loopback:
        if host.lower() == "localhost":
            return
        try:
            if ipaddress.ip_address(host).is_loopback:
                return
        except ValueError:
            pass
    raise ValueError("Terminal patch URL requires HTTPS or loopback HTTP")


def open_patch_url(url):
    validate_patch_url(url)
    allow_loopback = urllib.parse.urlsplit(url).scheme == "http"

    class PatchRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            validate_patch_url(newurl, allow_loopback)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    request = urllib.request.Request(url, headers={"User-Agent": "MeleeStageBuilder/1.0"})
    return urllib.request.build_opener(PatchRedirect()).open(request, timeout=30)


def file_matches(path, item):
    """The known byte length and all pinned digests identify an original or donor."""
    if not path.is_file() or path.is_symlink() or path.stat().st_size != item["size"]:
        return False
    digests = {key: hashlib.new(key) for key in item["hashes"]}
    with path.open("rb") as fp:
        for block in iter(lambda: fp.read(1024 * 1024), b""):
            for digest in digests.values():
                digest.update(block)
    return all(digests[key].hexdigest() == value for key, value in item["hashes"].items())


def executable(*names):
    for name in names:
        value = shutil.which(name)
        if value:
            return value
    raise ValueError("Install " + " or ".join(names) + " on PATH for this source")


def candidates(item, override):
    if override.get("mode") == "local" or item["acquisition"]["mode"] in ("user_supplied", "preserved_project_art"):
        return []
    urls = override.get("urls", item["acquisition"].get("urls", []))
    result = []
    for url in urls:
        parsed = urllib.parse.urlsplit(url)
        host, path = parsed.hostname or "", parsed.path.lower()
        mode = override.get("mode")
        if mode is None:
            if host in ("www.mediafire.com", "mediafire.com") and path.endswith("/file"):
                mode = "mediafire"
            elif host in ("www.youtube.com", "youtube.com", "youtu.be"):
                mode = "youtube"
            elif (host == "github.com" and "/releases/download/" in path
                    or host == "assets.textures.gg" or host == "web.archive.org"
                    or host == "gamebanana.com" and path.startswith("/dl/")
                    or Path(path).suffix in (".zip", ".dat", ".usd", ".png", ".webp", ".mp3", ".7z")):
                mode = "direct"
        if mode in ("direct", "mediafire", "youtube", "webp", "terminal_patch"):
            result.append((mode, url))
    return result


def fetch_one(mode, url, dst, item, override, on_bytes=None):
    if mode == "webp":
        from pack_source_art import prepare_webp
        source = {"size": override["source_size"], "hashes": {"sha256": override["source_sha256"]}}
        original = dst.with_suffix(".source")
        fetch_one("direct", url, original, source, {}, on_bytes)
        if not file_matches(original, source):
            raise ValueError("creator image differs from the input required for this preview")
        prepare_webp(original, dst, override["quality"])
        return
    if on_bytes:
        on_bytes(0, 0 if mode == "youtube" else item["size"])
    if mode == "youtube":
        tool = shutil.which("yt-dlp")
        if not tool:
            raise ValueError("yt-dlp is unavailable on PATH")
        command = [tool, "--ignore-config", "--no-playlist", "--no-part", "--no-progress", "--no-cache-dir",
                   "--socket-timeout", "20", "--retries", "1", "--fragment-retries", "1", "--fixup", "never",
                   "-f", "251[ext=webm]", "--max-filesize", str(item["size"]), "-o", str(dst), "--", url]
        # YouTube refuses some requests at random and serves the same one moments later.
        for delay in (2, 5, 10, None):
            try:
                run = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=90)
            except subprocess.TimeoutExpired as exc:
                raise ValueError("yt-dlp timed out retrieving WebM format 251") from exc
            error = run.stderr.lower()
            if not run.returncode or delay is None or not any(code in error for code in ("403", "429")):
                break
            dst.unlink(missing_ok=True)
            time.sleep(delay)
        if run.returncode:
            if "format is not available" in error or "no video formats" in error:
                raise ValueError("YouTube is not offering the recorded WebM format 251")
            if any(word in error for word in ("sign in", "sign-in", "bot", "403", "429", "private video",
                                               "video unavailable", "video is unavailable", "age-restricted")):
                raise ValueError("YouTube denied access to the recorded WebM format 251")
            raise ValueError(f"yt-dlp could not retrieve WebM format 251 (network or upstream error, exit {run.returncode})")
        if not dst.is_file():
            raise ValueError("WebM format 251 was unavailable or exceeded the pinned size")
        return
    if mode == "mediafire":
        with open_url(url) as page:
            parser = DownloadButton()
            parser.feed(page.read(2 * 1024 * 1024).decode("utf-8", "replace"))
            if not parser.url:
                raise ValueError("MediaFire returned no download link; supply the pinned file locally")
            url = urllib.parse.urljoin(page.geturl(), parser.url)
            if not (urllib.parse.urlsplit(url).hostname or "").lower().endswith(".mediafire.com"):
                raise ValueError("Unexpected MediaFire download host")
    opener = open_patch_url if mode == "terminal_patch" else open_url
    try:
        response = opener(url)
    except urllib.error.URLError as error:
        # Schannel uses the Windows certificate store and chain policy. It can
        # validate trusted archive sites whose CA metadata OpenSSL rejects.
        if (sys.platform != "win32" or mode == "terminal_patch" or
                not isinstance(error.reason, ssl.SSLCertVerificationError)):
            raise
        if on_bytes:
            on_bytes(0, 0)  # curl runs outside the Python streaming loop.
        curl = Path(os.environ["SystemRoot"]) / "System32/curl.exe"
        if not curl.is_file() or urllib.parse.urlsplit(url).scheme != "https":
            raise
        try:
            result = subprocess.run([str(curl), "--disable", "--fail", "--silent", "--show-error", "--location",
                                     "--proto", "=https", "--proto-redir", "=https", "--max-time", "90",
                                     "--max-filesize", str(item["size"]), "--user-agent", "MeleeStageBuilder/1.0",
                                     "--write-out", "%{http_code}", "--output", str(dst), "--", url],
                                    capture_output=True, timeout=100)
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError("the download timed out") from exc
        if result.returncode == 22 and result.stdout.strip().isdigit():
            code = int(result.stdout.strip())
            raise urllib.error.HTTPError(url, code, responses.get(code, "source request failed"), None, None)
        if result.returncode in (6, 7, 18, 28, 52, 55, 56, 92):
            raise ConnectionError("the connection to the source was interrupted")
        if result.returncode:
            raise ValueError(f"Windows HTTPS download failed (curl error {result.returncode})")
        if dst.stat().st_size != item["size"]:
            raise ValueError("Windows HTTPS download differs from the pinned size")
        return
    with response, dst.open("wb") as output:
        length = response.headers.get("Content-Length")
        if length and int(length) != item["size"]:
            raise ValueError(f"source length {length}, expected {item['size']}")
        remaining = item["size"]
        while block := response.read(min(1024 * 1024, remaining + 1)):
            remaining -= len(block)
            if remaining < 0:
                raise ValueError("download exceeds pinned size")
            output.write(block)
            if on_bytes:
                on_bytes(item["size"] - remaining, item["size"])
        if remaining:
            raise ConnectionError("the download ended before the complete file arrived")


def retry_delay(error, attempt):
    if isinstance(error, urllib.error.HTTPError):
        if error.code not in (408, 425, 429, 500, 502, 503, 504):
            return None
        after = (error.headers or {}).get("Retry-After")
        if after:
            # Leave longer server cooldowns for a subsequent manual Retry setup.
            return int(after) if after.isascii() and after.isdigit() and len(after) <= 2 and int(after) <= 10 else None
    else:
        reason = error.reason if isinstance(error, urllib.error.URLError) else error
        if not (isinstance(reason, (ConnectionError, TimeoutError, IncompleteRead))
                or isinstance(reason, socket.gaierror) and reason.errno == socket.EAI_AGAIN):
            return None
    return 2 ** attempt


def fetch_with_retry(mode, url, temporary, item, override, on_bytes, on_retry):
    for attempt in range(3):
        try:
            return fetch_one(mode, url, temporary, item, override, on_bytes)
        except (OSError, HTTPException) as exc:
            delay = retry_delay(exc, attempt)
            if attempt == 2 or delay is None:
                raise
            if on_retry:
                on_retry(attempt + 1, 2)
            time.sleep(delay)


def acquire(source_id, item, cache, local_by_size, overrides, offline, on_bytes=None, on_retry=None):
    """Local originals are used in place; only network copies are stored in this cache."""
    key = f"{source_id}:{item['id']}"
    target = assets.safe_path(cache, item["vault_path"])
    cached = target.exists()
    if cached and file_matches(target, item):
        return target, "cached"
    for path in local_by_size.get(item["size"], ()):
        if file_matches(path, item):
            return path, "supplied"
    if cached:
        raise ValueError("mismatched cache entry preserved: " + str(target))
    override = overrides.get(key, {})
    if key == "terminal_v2:disc" and not override:
        override = {"mode": "local", "reason": "supply the pinned Terminal V2 donor disc"}
    links = candidates(item, override)
    if offline and override.get("mode") == "youtube":
        raise ValueError("offline mode prevented a YouTube request")
    if not links or offline:
        raise ValueError(override.get("reason") or item["acquisition"].get("reason") or ("offline; supply pinned file" if offline else "supply pinned file"))
    target.parent.mkdir(parents=True, exist_ok=True)
    row = {"size": item["size"], "sha256": item["hashes"]["sha256"], "path": item["vault_path"]}
    failures = []
    for mode, url in links:
        try:
            with tempfile.TemporaryDirectory(dir=target.parent, prefix=".download-") as work:
                temporary = Path(work) / "payload"
                fetch_with_retry(mode, url, temporary, item, override, on_bytes, on_retry)
                if not file_matches(temporary, item):
                    if mode == "youtube":
                        raise ValueError("WebM format 251 differs from the original pinned size or SHA-256")
                    raise ValueError("upstream bytes differ from pinned original")
                assets.safe_path(cache, item["vault_path"])
                try:
                    assets.install_if_missing(temporary, target, row)
                except FileExistsError:
                    assets.verify_existing(target, row)
                return target, "downloaded"
        except (OSError, ValueError, HTTPException, subprocess.CalledProcessError) as exc:
            failures.append(f"{urllib.parse.urlsplit(url).hostname}: {exc}")
    raise ValueError(" | ".join(failures))


def donor_spec(source, recipe):
    steps = recipe["steps"]
    decoded = next((s["verified_output"] for s in steps if "verified_output" in s), None)
    extracted = next((s for s in steps if s["operation"] == "extract_pinned_patch_as_data"), {})
    sid = source["id"]
    if decoded and "disc_sha256" in decoded:
        return extracted, {"size": decoded["disc_size"], "hashes": {"sha256": decoded["disc_sha256"]}}
    identities = source.get("known_derived_identities", {})
    if sid == "animelee_dbz_costumes":
        return {"method": "zip_matching_patch", "expected_sha256": identities["patch_sha256"]}, {"hashes": {"md5": identities["patched_disc_md5"]}}
    if sid == "falco_pink_jacket":
        return {"method": "zip_matching_patch", "expected_sha256": identities["patch_sha256"]}, {"hashes": {"md5": identities["patched_iso_md5"]}}
    return None


def write_patch(archive, dst, step):
    method = step["method"]
    if method == "7z_member":
        with dst.open("wb") as fp:
            subprocess.run([executable("7zz", "7z", "7za"), "x", "-so", str(archive), step["archive_member"]],
                           stdout=fp, check=True)
    elif method == "bounded_byte_slice":
        with archive.open("rb") as fp:
            fp.seek(step["length_prefix_offset"])
            if int.from_bytes(fp.read(4), "little") != step["length"]:
                raise ValueError("embedded patch has unexpected length")
            fp.seek(step["archive_offset"])
            dst.write_bytes(fp.read(step["length"]))
    else:
        with zipfile.ZipFile(archive) as z:
            names = [step["archive_member"]] if method == "zip_member" else [
                name for name in z.namelist() if name.lower().endswith(".xdelta")]
            if len(names) != 1:
                raise ValueError("expected one pinned patch in the archive")
            with z.open(names[0]) as src, dst.open("wb") as fp:
                shutil.copyfileobj(src, fp, 1024 * 1024)
    if assets.digest(dst) != step["expected_sha256"]:
        raise ValueError("archive's patch differs from the pinned recipe")


@contextmanager
def decoded_donor(source, recipe, paths, iso, work):
    sid = source["id"]
    if sid == "terminal_v2":
        yield paths.get((sid, "disc"))
        return
    spec = donor_spec(source, recipe)
    if not spec or not iso:
        yield None
        return
    step, expected = spec
    patch, archive = paths.get((sid, "patch")), paths.get((sid, "archive"))
    if not patch and not archive:
        yield None
        return
    with tempfile.TemporaryDirectory(dir=work, prefix=".donor-") as td:
        if not patch:
            patch = Path(td) / "donor.xdelta"
            write_patch(archive, patch, step)
        donor = Path(td) / "donor.iso"
        subprocess.run([executable("xdelta3"), "-D", "-R", "-d", "-s", str(iso), str(patch), str(donor)],
                       check=True)
        item = dict(expected)
        item.setdefault("size", donor.stat().st_size)
        if not file_matches(donor, item):
            raise ValueError("decoded donor does not match recipe")
        yield donor
