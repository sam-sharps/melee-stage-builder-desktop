import os
from pathlib import Path
import shutil
import subprocess

import pytest


def test_private_update_tokens_stay_on_their_origin(tmp_path):
    source = Path(__file__).resolve().parents[1] / "stage_builder/windows/GitHubCredentials.cs"
    harness = tmp_path / "CredentialChecks.cs"
    harness.write_text(r"""
using System;
public static class CredentialChecks {
    const string Repo = "qa/stage-builder";
    const string TestValue = "stage-builder-local-test-credential";
    static void Check(string uri, bool test, string expected) {
        if (GitHubCredentials.ForReleaseApi(new Uri(uri), Repo, test) != expected)
            throw new InvalidOperationException("Unexpected credential selection for " + uri);
    }
    public static void Main() {
        // Synthetic strings take precedence over any login on the developer's machine.
        Environment.SetEnvironmentVariable("GH_TOKEN", "fixture-gh-token");
        Environment.SetEnvironmentVariable("GITHUB_TOKEN", "fixture-secondary");
        Environment.SetEnvironmentVariable("MSB_UPDATE_QA_TOKEN", null);
        const string api = "https://api.github.com/repos/qa/stage-builder/releases/";
        const string local = "http://127.0.0.1:42685/api/v3/repos/qa/stage-builder/releases/";
        Check(api+"latest", false, "fixture-gh-token");
        Check(api+"assets/1234", false, "fixture-gh-token");
        Check(api+"tags/v0.2.0.18-windows", false, "fixture-gh-token");
        Check(local+"latest", false, null);
        Check(local+"latest", true, null);
        Environment.SetEnvironmentVariable("MSB_UPDATE_QA_TOKEN", "fixture-gh-token");
        Check(local+"latest", true, null);
        Environment.SetEnvironmentVariable("MSB_UPDATE_QA_TOKEN", TestValue);
        Check(local+"assets/42", true, TestValue);
        Check("https://release-assets.githubusercontent.com/repos/qa/stage-builder/releases/assets/123", false, null);
        Check("https://api.github.com/repos/qa/other/releases/latest", false, null);
        Check("https://api.github.com:447/repos/qa/stage-builder/releases/latest", false, null);
        Check("https://name@api.github.com/repos/qa/stage-builder/releases/latest", false, null);
        Check("http://api.github.com/repos/qa/stage-builder/releases/latest", false, null);
        Check(api+"latest?redirect=1", false, null);
        Check(api+"assets/x", false, null);
        Check(api+"latest", true, null);
    }
}
""", encoding="utf-8")
    shutil.copyfile(source, tmp_path / source.name)
    env = dict(os.environ)
    if os.name == "nt":
        compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        command, runner = [str(compiler)], []
    else:
        wine = shutil.which("wine")
        prefix = Path(env.get("WINEPREFIX", Path.home() / ".wine"))
        framework = "windows/Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        if not wine or not (prefix / "drive_c" / framework).is_file():
            pytest.skip("Windows .NET Framework or an existing Wine .NET prefix is required")
        env["WINEDEBUG"] = "-all"
        command, runner = [wine, "C:\\" + framework.replace("/", "\\")], [wine]
    subprocess.run([*command, "/nologo", "/out:CredentialChecks.exe", source.name, harness.name],
                   cwd=tmp_path, env=env, check=True, timeout=60)
    subprocess.run([*runner, str(tmp_path / "CredentialChecks.exe")], cwd=tmp_path, env=env,
                   check=True, timeout=60)
