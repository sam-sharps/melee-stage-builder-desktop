using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

internal sealed class UpdateRelease
{
    internal const string Installer = "Melee-Stage-Builder-Setup.exe";
    internal const string Manifest = "windows-update.json";
    internal const string Signature = "windows-update.sig";
    internal Version Version;
    internal long Size;
    internal string Hash;
    internal byte[] Document, Proof;

    internal static Version ParseVersion(string value)
    {
        Version v;
        if (!System.Version.TryParse(value, out v) || v.Revision < 0 || v.ToString(4) != value ||
            v.Major > 65535 || v.Minor > 65535 || v.Build > 65535 || v.Revision > 65535)
            throw new InvalidDataException("Invalid Windows release number.");
        return v;
    }

    internal static UpdateRelease Verify(byte[] raw, byte[] signature)
    {
        if (raw.Length > 8192 || signature.Length != 384) throw new InvalidDataException("Invalid release metadata length.");
        using (var rsa = new RSACng()) {
            rsa.ImportParameters(new RSAParameters { Modulus = Convert.FromBase64String(UpdateTrust.Modulus),
                                                      Exponent = new byte[] { 1, 0, 1 } });
            if (!rsa.VerifyData(raw, signature, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1))
                throw new InvalidDataException("Release signature did not verify.");
        }
        var json = new JavaScriptSerializer { MaxJsonLength = 8192, RecursionLimit = 4 };
        var d = json.Deserialize<Dictionary<string,object>>(new UTF8Encoding(false,true).GetString(raw));
        if (d == null || d.Count != 9 || !object.Equals(d["schema"], 1) ||
            !object.Equals(d["product"], "melee-stage-builder") || !object.Equals(d["platform"], "windows-x64") ||
            !object.Equals(d["channel"], "release") || !object.Equals(d["asset"], Installer))
            throw new InvalidDataException("This release is for a different application.");
        var ver = ParseVersion(d["version"] as string);
        var sha = d["sha256"] as string;
        if (!object.Equals(d["tag"], "v" + ver + "-windows") ||
            sha == null || !System.Text.RegularExpressions.Regex.IsMatch(sha, @"\A[0-9a-f]{64}\z") ||
            (!(d["size"] is int) && !(d["size"] is long)))
            throw new InvalidDataException("Invalid release description.");
        long size = Convert.ToInt64(d["size"], CultureInfo.InvariantCulture);
        if (size <= 0 || size > 2L*1024*1024*1024) throw new InvalidDataException("Invalid installer length.");
        return new UpdateRelease { Version=ver, Size=size, Hash=sha, Document=raw, Proof=signature };
    }

    internal static UpdateRelease Latest()
    {
        using (var manifest = new MemoryStream())
        using (var sig = new MemoryStream())
        using (var stop = new CancellationTokenSource(TimeSpan.FromSeconds(12))) {
            var latest = GitHubAssets.Release("latest",stop.Token);
            GitHubAssets.Asset(latest.Ids[Manifest],manifest,8192,false,null,stop.Token);
            GitHubAssets.Asset(latest.Ids[Signature],sig,384,true,null,stop.Token);
            var signed=Verify(manifest.ToArray(),sig.ToArray());
            if(latest.Tag!="v"+signed.Version+"-windows")throw new InvalidDataException("Signed version differs from the GitHub release tag.");
            return signed;
        }
    }

    internal static string Hex(byte[] raw) { return BitConverter.ToString(raw).Replace("-","").ToLowerInvariant(); }

    internal void CheckFile(Stream file)
    {
        if (file.Length != Size) throw new InvalidDataException("Installer size did not match its signed manifest.");
        using (var sha = SHA256.Create()) {
            if (Hex(sha.ComputeHash(file)) != Hash) throw new InvalidDataException("Installer hash did not match its signed manifest.");
        }
    }

    internal void Stage(string root, Action<string,int> report, CancellationToken stop)
    {
        var ready = Path.Combine(root,Version.ToString());
        if (Directory.Exists(ready)) {
            // An incomplete or corrupted cached entry should recover on this launch.
            try { using (var f=File.OpenRead(Path.Combine(ready,Installer))) CheckFile(f); return; }
            catch (Exception ex) { if (!(ex is IOException) && !(ex is InvalidDataException)) throw; }
            Clear(ready);
        }
        var temp = Path.Combine(root,"incoming-"+Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(temp);
        try {
            using (var deadline = CancellationTokenSource.CreateLinkedTokenSource(stop)) {
                deadline.CancelAfter(TimeSpan.FromMinutes(20));
                using (var f=new FileStream(Path.Combine(temp,Installer),FileMode.CreateNew,FileAccess.ReadWrite,FileShare.None)) {
                    int previous=-1;
                    var tag="v"+Version+"-windows";
                    var release=GitHubAssets.Release("tags/"+tag,deadline.Token);
                    if(release.Tag!=tag)throw new InvalidDataException("Unexpected tagged release.");
                    GitHubAssets.Asset(release.Ids[Installer],f,Size,true,
                        delegate(long received) { int percent=(int)(received*100L/Size);
                            if(percent!=previous){ previous=percent; report("Downloading version "+Version,percent); } },deadline.Token);
                    report("Verifying the download",100);
                    f.Position=0; CheckFile(f); f.Flush(true);
                }
            }
            File.WriteAllBytes(Path.Combine(temp,Manifest),Document);
            File.WriteAllBytes(Path.Combine(temp,Signature),Proof);
            Directory.Move(temp,ready);
        } finally { if (Directory.Exists(temp)) Clear(temp); }
    }

    internal static void Clear(string dir)
    {
        if ((File.GetAttributes(dir) & FileAttributes.ReparsePoint) != 0) return;
        foreach(string f in new string[]{Installer,Manifest,Signature}) File.Delete(Path.Combine(dir,f));
        Directory.Delete(dir,false);
    }
}
