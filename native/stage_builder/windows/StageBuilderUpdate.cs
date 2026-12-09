using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Win32;

internal static class StageBuilderUpdate
{
    const string Launcher = "Melee Stage Builder.exe";
    const string RegistryPath = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\{2F8A2D6E-11DF-4D6A-A900-68D029B8F32A}_is1";
    static string install, cache, logPath, gateName;

    static void Log(string message)
    {
        try {
            if (File.Exists(logPath) && new FileInfo(logPath).Length > 1024*1024) {
                File.Copy(logPath,logPath+".previous",true); File.Delete(logPath);
            }
            File.AppendAllText(logPath,DateTime.UtcNow.ToString("u")+" "+message.Replace('\r',' ').Replace('\n',' ')+"\r\n");
        } catch(IOException) {} catch(UnauthorizedAccessException) {}
    }

    // CreateProcess argument quoting. Paths, empty strings and trailing slashes survive a relaunch.
    static string Quote(string value)
    {
        var s=new StringBuilder("\""); int slashes=0;
        foreach(char c in value){
            if(c=='\\'){slashes++;continue;}
            if(c=='"') s.Append('\\',slashes+1);
            s.Append('\\',slashes).Append(c); slashes=0;
        }
        return s.Append('\\',slashes*2).Append('"').ToString();
    }

    static Version Installed()
    {
        using(var hive=RegistryKey.OpenBaseKey(RegistryHive.CurrentUser,RegistryView.Registry64))
        using(var key=hive.OpenSubKey(RegistryPath)) {
            if(key==null) return null;
            string location=key.GetValue("InstallLocation") as string;
            if(String.IsNullOrEmpty(location) || !String.Equals(Path.GetFullPath(location).TrimEnd('\\'),install,StringComparison.OrdinalIgnoreCase)) return null;
            var registered=UpdateRelease.ParseVersion(key.GetValue("DisplayVersion") as string);
            var f=FileVersionInfo.GetVersionInfo(Path.Combine(install,Launcher));
            var binary=new Version(f.FileMajorPart,f.FileMinorPart,f.FileBuildPart,f.FilePrivatePart);
            if(registered!=binary) throw new InvalidDataException("Registered version differs from the installed launcher.");
            return registered;
        }
    }

    static Process SpawnGame(string[] args)
    {
        var info=new ProcessStartInfo(Path.Combine(install,Launcher),string.Join(" ",args.Select(Quote))) {
            WorkingDirectory=install,UseShellExecute=false
        };
        // This flag is confined to the new launcher's environment and removed before the game starts.
        info.EnvironmentVariables["MSB_LAUNCH_AFTER_UPDATE"]="1";
        return Process.Start(info);
    }

    // Opening a game and replacing its files are serialized. Downloads never hold this gate.
    static Process Play(string[] args)
    {
        using(var gate=new Mutex(false,gateName)){
            Enter(gate);
            try{return SpawnGame(args);}finally{gate.ReleaseMutex();}
        }
    }

    [System.Runtime.InteropServices.DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr window);
    static bool FocusGame()
    {
        foreach(var p in Process.GetProcessesByName("melee")){
            using(p) try{
                if(!p.HasExited && p.MainWindowHandle!=IntPtr.Zero &&
                    String.Equals(p.MainModule.FileName,Path.Combine(install,"melee.exe"),StringComparison.OrdinalIgnoreCase)){
                    SetForegroundWindow(p.MainWindowHandle);return true;
                }
            }catch(InvalidOperationException){}catch(System.ComponentModel.Win32Exception){}
        }
        return false;
    }

    static bool AppInUse()
    {
        // Includes separately started engines and the detached library window or background asset job.
        int session; using(var self=Process.GetCurrentProcess()) session=self.SessionId;
        foreach(string name in new string[]{"Melee Stage Builder","melee","StageStudio","python","pythonw"}) {
            foreach(var p in Process.GetProcessesByName(name)) {
                using(p) try {
                    if(p.SessionId!=session) continue;
                    if(!p.HasExited && p.MainModule.FileName.StartsWith(install+"\\",StringComparison.OrdinalIgnoreCase)) return true;
                } catch(InvalidOperationException) { } catch(System.ComponentModel.Win32Exception) {
                    // A process we cannot inspect is not a reason to interrupt a game or an installation.
                    if(name=="Melee Stage Builder" || name=="melee" || name=="StageStudio") return true;
                }
            }
        }
        return false;
    }

    static UpdateRelease Cached(Version current)
    {
        UpdateRelease best=null;
        foreach(string dir in Directory.GetDirectories(cache)) {
            string name=Path.GetFileName(dir); Version v;
            if(!Version.TryParse(name,out v) || v<=current || (best!=null && v<=best.Version)) continue;
            try {
                if((File.GetAttributes(dir)&FileAttributes.ReparsePoint)!=0) continue;
                var manifest=Path.Combine(dir,UpdateRelease.Manifest);
                var signature=Path.Combine(dir,UpdateRelease.Signature);
                if(new FileInfo(manifest).Length>8192 || new FileInfo(signature).Length!=384) continue;
                var rel=UpdateRelease.Verify(File.ReadAllBytes(manifest),File.ReadAllBytes(signature));
                if(rel.Version==v && name==v.ToString() && File.Exists(Path.Combine(dir,UpdateRelease.Installer))) best=rel;
            } catch(Exception e){Log("Ignoring incomplete cached release: "+e.Message);}
        }
        return best;
    }

    static void Apply(UpdateRelease rel,Action<string,int> report,CancellationToken stop)
    {
        var installed=Installed();
        if(installed==null || rel.Version<=installed || AppInUse()){Log("Deferring installation while the app is in use or already current.");return;}
        rel.Stage(cache,report,stop);
        stop.ThrowIfCancellationRequested();
        string dir=Path.Combine(cache,rel.Version.ToString());
        string exe=Path.Combine(dir,UpdateRelease.Installer);
        // Deny writes and deletion from the hash check until Setup exits.
        using(var gate=new Mutex(false,gateName)){
        Enter(gate);
        try {
        using(var verified=new FileStream(exe,FileMode.Open,FileAccess.Read,FileShare.Read)) {
            rel.CheckFile(verified);
            stop.ThrowIfCancellationRequested();
            if(AppInUse()){Log("Update staged for the next launch.");return;}
            installed=Installed();
            if(installed==null || rel.Version<=installed) return;
            report("Installing version "+rel.Version,-1);
            stop.ThrowIfCancellationRequested();
            var args="/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /NOCLOSEAPPLICATIONS /NORESTARTAPPLICATIONS "+
                     Quote("/DIR="+install)+" "+Quote("/LOG="+Path.Combine(Path.GetDirectoryName(logPath),"update-setup.log"));
            using(var p=Process.Start(new ProcessStartInfo(exe,args){WorkingDirectory=dir,UseShellExecute=false})) {
                p.WaitForExit();
                if(p.ExitCode!=0) throw new IOException("Setup returned "+p.ExitCode+".");
            }
            if(Installed()!=rel.Version) throw new InvalidDataException("Setup finished without registering the requested version.");
            Log("Installed "+rel.Version+".");
        }
        UpdateRelease.Clear(dir);
        } finally {gate.ReleaseMutex();}
        }
    }

    static bool Enter(Mutex mutex) {
        try {return mutex.WaitOne();} catch(AbandonedMutexException){return true;}
    }

    static bool TryEnter(Mutex mutex,int milliseconds)
    {
        try {return mutex.WaitOne(milliseconds);} catch(AbandonedMutexException){return true;}
    }

    static UpdateRelease Select(Task<UpdateRelease> fetch,Version current,UpdateRelease cached)
    {
        try {
            var latest=fetch.GetAwaiter().GetResult();
            Log("Installed "+current+"; latest "+latest.Version+".");
            // A publisher may withdraw a newer release before its staged installer runs.
            if(cached!=null && cached.Version>latest.Version){
                try{UpdateRelease.Clear(Path.Combine(cache,cached.Version.ToString()));}catch(IOException){}
            }
            return latest.Version>current ? latest : null;
        } catch(Exception ex){Log("Release check unavailable: "+ex.Message);return cached;}
    }

    static void CleanOldRunners()
    {
        string here=AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
        string parent=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                   "Melee Stage Builder","Updates","runners");
        if(!String.Equals(Path.GetDirectoryName(here),parent,StringComparison.OrdinalIgnoreCase)) return;
        foreach(var dir in Directory.GetDirectories(parent)) {
            Guid id;
            if(!Guid.TryParseExact(Path.GetFileName(dir),"B",out id) || String.Equals(dir,here,StringComparison.OrdinalIgnoreCase)) continue;
            try {
                if(Directory.GetLastWriteTimeUtc(dir)>DateTime.UtcNow.AddDays(-1) || (File.GetAttributes(dir)&FileAttributes.ReparsePoint)!=0)continue;
                File.Delete(Path.Combine(dir,"StageBuilderUpdate.exe"));
                Directory.Delete(dir,false);
            } catch(IOException){} catch(UnauthorizedAccessException){}
        }
    }

    [STAThread]
    static int Main(string[] received)
    {
        if(received.Length<2 || !Path.IsPathRooted(received[0]))return 1;
        int parentId;
        if(!int.TryParse(received[1],out parentId) || parentId<=0)return 1;
        install=Path.GetFullPath(received[0]).TrimEnd('\\');
        string[] args=received.Skip(2).ToArray();
        // Never treat a command-line directory as a launch target until registration matches.
        using(var h=RegistryKey.OpenBaseKey(RegistryHive.CurrentUser,RegistryView.Registry64))
        using(var k=h.OpenSubKey(RegistryPath)) {
            string known=k==null ? null : k.GetValue("InstallLocation") as string;
            if(String.IsNullOrEmpty(known) || !String.Equals(Path.GetFullPath(known).TrimEnd('\\'),install,StringComparison.OrdinalIgnoreCase))return 1;
        }
        Process game=null; bool launch=true;
        gateName=@"Local\MeleeStageBuilder.Install.2F8A2D6E";
        try {
            string profile=Environment.GetEnvironmentVariable("MELEE_USER_DIR") ?? Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),"native-melee-stage-builder");
            logPath=Path.Combine(profile,"Logs","update.log"); Directory.CreateDirectory(Path.GetDirectoryName(logPath));
            string hash; using(var sha=SHA256.Create()) hash=UpdateRelease.Hex(sha.ComputeHash(Encoding.UTF8.GetBytes(install.ToUpperInvariant()))).Substring(0,24);
            cache=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Melee Stage Builder","Updates",hash);
            Directory.CreateDirectory(cache);
            CleanOldRunners();
            try {using(var parent=Process.GetProcessById(parentId))parent.WaitForExit(2000);} catch(ArgumentException){}
            ServicePointManager.SecurityProtocol=SecurityProtocolType.Tls12;
            using(var mutex=new Mutex(false,@"Local\MeleeStageBuilder.Update."+hash)) {
                if(!TryEnter(mutex,250)){
                    // An existing check or download cannot block a second launch. The install gate
                    // still prevents either launcher from opening files during an actual upgrade.
                    if(args.Length==0 && FocusGame()){launch=false;return 0;}
                    game=Play(args);return 0;
                }
                UpdateRelease rel=null;
                try {
                    Version current=Installed();
                    if(current==null){launch=false;return 0;}
                    if(AppInUse()){
                        Log("The installed app is already running.");
                        if(args.Length==0 && FocusGame())launch=false;
                        return 0;
                    }
                    var cached=Cached(current);
                    var fetch=Task.Factory.StartNew<UpdateRelease>(UpdateRelease.Latest);
                    var check=((IAsyncResult)fetch).AsyncWaitHandle;
                    if(!check.WaitOne(850)){
                        if(cached!=null){
                            UpdateWindow.Run(delegate(Action<string,int> report,CancellationToken stop){
                                report("Checking for the latest release",-1);
                                if(WaitHandle.WaitAny(new WaitHandle[]{check,stop.WaitHandle})!=0)stop.ThrowIfCancellationRequested();
                                var selected=Select(fetch,current,cached);
                                if(selected!=null)Apply(selected,report,stop);
                            });
                            return 0;
                        }
                        game=Play(args);
                    }
                    rel=Select(fetch,current,cached);
                    if(rel==null)return 0;
                    if(game==null) {
                        UpdateWindow.Run(delegate(Action<string,int> report,CancellationToken stop){Apply(rel,report,stop);});
                        return 0;
                    }
                    rel.Stage(cache,delegate{},CancellationToken.None);
                    Log("Downloaded "+rel.Version+" while playing.");
                } finally {
                    try {if(launch && game==null)game=Play(args);}finally{mutex.ReleaseMutex();}
                }
                if(game!=null && rel!=null) {
                    game.WaitForExit();
                    Enter(mutex);
                    try {Apply(rel,delegate{},CancellationToken.None);} finally {mutex.ReleaseMutex();}
                }
            }
        } catch(Exception ex){Log("Update skipped: "+ex.Message);}
        finally {
            if(game==null && launch) {
                try {using(var started=Play(args)) {}}
                catch(Exception ex){System.Windows.Forms.MessageBox.Show("Could not open Melee Stage Builder.\n\n"+ex.Message,"Melee Stage Builder");}
            } else if(game!=null) game.Dispose();
        }
        return 0;
    }
}
