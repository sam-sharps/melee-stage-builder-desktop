#!/usr/bin/env -S uv run python
"""Build the embedded Windows editor surface with Microsoft's pinned WebView2 SDK."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile

HERE = Path(__file__).resolve().parent
VERSION = "1.0.4370.26"
PACKAGE_SHA256 = "1c0dacac84b70109b3fd42f90c53a0ba942abc3a87590d7a4e0ccd86e4a06cf4"
ASSEMBLIES = ("Microsoft.Web.WebView2.Core.dll",)


def build(output: Path) -> None:
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        package = Path(tmp) / "webview2.nupkg"
        url = f"https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/{VERSION}/microsoft.web.webview2.{VERSION}.nupkg"
        with urllib.request.urlopen(url, timeout=60) as response, package.open("wb") as dest:
            shutil.copyfileobj(response, dest)
        with package.open("rb") as src:
            if hashlib.file_digest(src, "sha256").hexdigest() != PACKAGE_SHA256:
                raise ValueError("WebView2 SDK does not match the pinned release")
        with zipfile.ZipFile(package) as archive:
            for name in ASSEMBLIES:
                (output / name).write_bytes(archive.read("lib/net462/" + name))
            (output / "WebView2Loader.dll").write_bytes(archive.read("runtimes/win-x64/native/WebView2Loader.dll"))
            (output / "WebView2-LICENSE.txt").write_bytes(archive.read("LICENSE.txt"))
    subprocess.run([str(compiler), "/nologo", "/optimize+", "/target:winexe", "/platform:x64",
                    "/reference:System.Windows.Forms.dll", "/reference:System.Drawing.dll",
                    *["/reference:" + str(output / name) for name in ASSEMBLIES],
                    "/out:" + str(output / "StageStudio.exe"), str(HERE / "StageStudio.cs")], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    build(parser.parse_args().output)
