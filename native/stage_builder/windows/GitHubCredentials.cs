using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Threading.Tasks;

internal static class GitHubCredentials
{
    static readonly object gate = new object();
    static string previousRepo, previousToken;

    // Called for the original API request. Redirects to signed CDN URLs need no credential.
    internal static string ForReleaseApi(Uri uri, string ownerRepo, bool isTestFeed)
    {
        if (uri == null || !uri.IsAbsoluteUri || uri.UserInfo.Length != 0 || uri.Query.Length != 0 ||
            uri.Fragment.Length != 0 || ownerRepo == null ||
            !Regex.IsMatch(ownerRepo, @"\A[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\z")) return null;
        string apiPath = (isTestFeed ? "/api/v3/repos/" : "/repos/") + ownerRepo + "/releases/";
        if (!uri.AbsolutePath.StartsWith(apiPath, StringComparison.OrdinalIgnoreCase)) return null;
        string endpoint = uri.AbsolutePath.Substring(apiPath.Length);
        if (endpoint != "latest" && !Regex.IsMatch(endpoint, @"\A(?:assets/[0-9]+|tags/v[0-9]+(?:\.[0-9]+){3}-windows)\z")) return null;
        if (isTestFeed) {
            if (!uri.IsLoopback || uri.Scheme != Uri.UriSchemeHttp) return null;
            // Ignore the user's normal GitHub/Git credentials entirely in a test build.
            const string fixture = "stage-builder-local-test-credential";
            return Environment.GetEnvironmentVariable("MSB_UPDATE_QA_TOKEN") == fixture ? fixture : null;
        }
        if (!uri.Host.Equals("api.github.com", StringComparison.OrdinalIgnoreCase) ||
            uri.Scheme != Uri.UriSchemeHttps || !uri.IsDefaultPort) return null;
        lock (gate) {
            if (!String.Equals(previousRepo, ownerRepo, StringComparison.OrdinalIgnoreCase)) {
                previousToken = TokenValue(Environment.GetEnvironmentVariable("GH_TOKEN")) ??
                    TokenValue(Environment.GetEnvironmentVariable("GITHUB_TOKEN")) ??
                    FromGitHubCli() ?? FromWindowsStore("git:https://github.com/" + ownerRepo + ".git") ??
                    FromWindowsStore("git:https://github.com/" + ownerRepo) ??
                    FromWindowsStore("git:https://github.com");
                previousRepo = ownerRepo;
            }
            return previousToken;
        }
    }

    static string TokenValue(string value)
    {
        return value != null && value.Length <= 4096 &&
            Regex.IsMatch(value, @"\A[A-Za-z0-9._~-]+\z") ? value : null;
    }

    static string FromGitHubCli()
    {
        // Resolve trusted installation locations directly. Games and downloads can be started
        // from arbitrary working directories, so running the first gh.exe in PATH is unsafe.
        string[] roots = {
            Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),
            Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86),
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs")
        };
        foreach (string root in roots) {
            if (!Path.IsPathRooted(root)) continue;
            string executable = Path.Combine(root, "GitHub CLI", "gh.exe");
            if (!File.Exists(executable)) continue;
            var start = new ProcessStartInfo(executable, "auth token --hostname github.com") {
                WorkingDirectory = Path.GetDirectoryName(executable),
                UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true
            };
            start.EnvironmentVariables["GH_PROMPT_DISABLED"] = "1";
            start.EnvironmentVariables["GH_NO_UPDATE_NOTIFIER"] = "1";
            start.EnvironmentVariables.Remove("GH_DEBUG");
            try {
                using (var process = Process.Start(start)) {
                    process.StandardInput.Close();
                    var output = Task.Factory.StartNew<string>(process.StandardOutput.ReadToEnd);
                    var error = Task.Factory.StartNew<string>(process.StandardError.ReadToEnd);
                    if (!process.WaitForExit(1200)) {
                        try { process.Kill(); } catch (InvalidOperationException) {}
                        return null;
                    }
                    if (process.ExitCode != 0 || !Task.WaitAll(new Task[]{output,error}, 120)) return null;
                    return TokenValue(output.Result.TrimEnd('\r','\n'));
                }
            } catch (Exception) { return null; } // An unusable optional CLI falls back to GCM.
        }
        return null;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct Credential {
        public uint Flags, Type;
        public IntPtr TargetName, Comment;
        public System.Runtime.InteropServices.ComTypes.FILETIME LastWritten;
        public uint BlobSize;
        public IntPtr Blob;
        public uint Persist, AttributeCount;
        public IntPtr Attributes, TargetAlias, UserName;
    }

    [DllImport("advapi32.dll", EntryPoint="CredReadW", CharSet=CharSet.Unicode, ExactSpelling=true)]
    static extern bool CredRead(string targetName, uint type, uint flags, out IntPtr result);
    [DllImport("advapi32.dll")] static extern void CredFree(IntPtr credential);

    static string FromWindowsStore(string target)
    {
        IntPtr address;
        if (!CredRead(target, 1 /* CRED_TYPE_GENERIC */, 0, out address)) return null;
        try {
            var credential = (Credential)Marshal.PtrToStructure(address, typeof(Credential));
            if (credential.Blob == IntPtr.Zero || credential.BlobSize == 0 ||
                credential.BlobSize > 8192 || credential.BlobSize % 2 != 0) return null;
            string token = TokenValue(Marshal.PtrToStringUni(credential.Blob, (int)credential.BlobSize / 2).TrimEnd('\0'));
            // Git Credential Manager may have stored another kind of secret here. Only recognizable
            // GitHub access tokens belong in a release API request, never passwords or refresh tokens.
            return token != null && Regex.IsMatch(token, @"\A(?:github_pat_|gh[pous]_)") ? token : null;
        } finally { CredFree(address); }
    }
}
