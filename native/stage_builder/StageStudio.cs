using System;
using System.Diagnostics;
using System.Collections.Generic;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;

// The SDL window owns this HWND from creation. The WebView message loop lives
// on a separate STA so console export and browser dialogs can never stall SDL.
internal sealed class StageStudio : NativeWindow, IDisposable
{
    private const int WS_CHILD = 0x40000000, WS_CLIPCHILDREN = 0x02000000;
    private const int WM_DESTROY = 2, WM_SETFOCUS = 7;
    private const int SyncStudioVisibility = 0x8000 + 83; // WM_APP, also in stage_studio.hpp
    private const int StudioAction = 0x8000 + 84;
    // Order matches PcStudioAction in native_chrome.h.
    private static readonly string[] Actions = { "", "up", "down", "left", "right", "accept", "back", "previous", "next" };
    private readonly IntPtr parent;
    private readonly uint parentProcess;
    private readonly Uri origin;
    private readonly Timer layout = new Timer { Interval = 50 };
    private Rectangle previousBounds;
    private Point previousOrigin;
    private CoreWebView2Controller controller;
    private readonly HashSet<CoreWebView2DownloadOperation> downloads = new HashSet<CoreWebView2DownloadOperation>();
    private bool returningHome, disposed;
    private int exitCode = 1;

    [StructLayout(LayoutKind.Sequential)]
    private struct Rect { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] private static extern bool GetClientRect(IntPtr hwnd, out Rect rect);
    [DllImport("user32.dll")] private static extern bool ClientToScreen(IntPtr hwnd, ref Point point);
    [DllImport("user32.dll")] private static extern bool SetWindowPos(IntPtr hwnd, IntPtr after, int x, int y, int width, int height, uint flags);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint pid);
    [DllImport("user32.dll")] private static extern IntPtr GetWindowDpiAwarenessContext(IntPtr hwnd);
    [DllImport("user32.dll")] private static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll")] private static extern bool ShowWindow(IntPtr hwnd, int command);

    private StageStudio(IntPtr owner, uint ownerProcess, Uri url)
    {
        parent = owner;
        parentProcess = ownerProcess;
        origin = url;
        CreateHandle(new CreateParams {
            Parent = parent, Caption = "Stage library and console ISO", Style = WS_CHILD | WS_CLIPCHILDREN
        });
        layout.Tick += (s, e) => UpdateLayout();
        layout.Start();
        UpdateLayout();
    }

    private void UpdateLayout()
    {
        uint pid;
        Rect rect;
        if (GetWindowThreadProcessId(parent, out pid) == 0 || pid != parentProcess || !GetClientRect(parent, out rect)) {
            Dispose();
            return;
        }
        var bounds = new Rectangle(0, 0, rect.Right, rect.Bottom);
        if (previousBounds != bounds) {
            SetWindowPos(Handle, IntPtr.Zero, 0, 0, bounds.Width, bounds.Height, 0x0010); // keep current keyboard focus
            if (controller != null) controller.Bounds = bounds;
            previousBounds = bounds;
        }
        var point = Point.Empty;
        if (ClientToScreen(parent, ref point) && previousOrigin != point) {
            if (controller != null) controller.NotifyParentWindowPositionChanged();
            previousOrigin = point;
        }
    }

    private bool IsEditor(Uri uri)
    {
        return uri.Scheme == origin.Scheme && uri.Host == origin.Host && uri.Port == origin.Port && uri.UserInfo.Length == 0;
    }

    private static string Profile()
    {
        var profile = Environment.GetEnvironmentVariable("MELEE_USER_DIR");
        return String.IsNullOrEmpty(profile)
            ? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Melee Stage Builder")
            : profile;
    }

    private static void LogError(string detail)
    {
        try {
            var dir = Path.Combine(Profile(), "Logs");
            Directory.CreateDirectory(dir);
            File.AppendAllText(Path.Combine(dir, "studio-webview.log"),
                DateTimeOffset.Now.ToString("o") + " " + detail + Environment.NewLine);
        } catch (IOException) {} catch (UnauthorizedAccessException) {}
    }

    private void ReturnHome()
    {
        returningHome = true;
        if (downloads.Count > 0) {
            controller.CoreWebView2.PostWebMessageAsString("saving-file");
            return;
        }
        exitCode = 0;
        // Closing a controller inside its navigation callback is unsupported.
        Application.Idle -= CloseWhenIdle;
        Application.Idle += CloseWhenIdle;
    }

    private void TrackDownload(CoreWebView2DownloadOperation download)
    {
        downloads.Add(download);
        EventHandler<object> changed = null;
        changed = (s, e) => {
            if (download.State == CoreWebView2DownloadState.InProgress) return;
            download.StateChanged -= changed;
            downloads.Remove(download);
            if (disposed) return;
            if (download.State == CoreWebView2DownloadState.Interrupted) {
                returningHome = false;
                LogError("Download interrupted: " + download.InterruptReason);
                controller.CoreWebView2.PostWebMessageAsString("save-failed");
            } else if (returningHome && downloads.Count == 0) ReturnHome();
        };
        download.StateChanged += changed;
        changed(download, EventArgs.Empty);
    }

    private async void OpenEditor(object sender, EventArgs args)
    {
        Application.Idle -= OpenEditor;
        try {
            // The page loads while it is hidden. Windows runs hidden pages at the lowest priority, where a busy computer never gets to them.
            var options = new CoreWebView2EnvironmentOptions("--disable-renderer-backgrounding");
            var environment = await CoreWebView2Environment.CreateAsync(null, Path.Combine(Profile(), "StudioWebView"), options);
            if (disposed) return;
            var browser = await environment.CreateCoreWebView2ControllerAsync(Handle);
            if (disposed) { browser.Close(); return; }
            controller = browser;
            controller.Bounds = previousBounds;
            var core = controller.CoreWebView2;
            core.NavigationStarting += (s, e) => {
                Uri uri;
                if (!Uri.TryCreate(e.Uri, UriKind.Absolute, out uri) || !IsEditor(uri)) {
                    e.Cancel = true;
                } else if (uri.AbsolutePath == "/__stage_builder_home__") {
                    e.Cancel = true;
                    ReturnHome();
                }
            };
            core.NewWindowRequested += (s, e) => {
                e.Handled = true;
                Uri uri;
                if (e.IsUserInitiated && Uri.TryCreate(e.Uri, UriKind.Absolute, out uri)) {
                    if (IsEditor(uri)) core.Navigate(uri.AbsoluteUri);
                    else if (uri.Scheme == "https") Process.Start(new ProcessStartInfo(uri.AbsoluteUri) { UseShellExecute = true });
                }
            };
            core.DownloadStarting += (s, e) => {
                var deferral = e.GetDeferral();
                System.Threading.SynchronizationContext.Current.Post(_ => {
                    try {
                        using (var dialog = new SaveFileDialog()) {
                            dialog.FileName = Path.GetFileName(e.ResultFilePath);
                            dialog.OverwritePrompt = true;
                            if (!disposed && dialog.ShowDialog(this) == DialogResult.OK) {
                                e.ResultFilePath = dialog.FileName;
                                TrackDownload(e.DownloadOperation);
                            } else e.Cancel = true;
                        }
                        e.Handled = true;
                    } finally { deferral.Complete(); }
                }, null);
            };
            core.NavigationCompleted += (s, e) => {
                if (!e.IsSuccess && e.WebErrorStatus != CoreWebView2WebErrorStatus.OperationCanceled) {
                    Application.Idle += CloseWhenIdle;
                    return;
                }
                if (e.IsSuccess) {
                    ShowWindow(Handle, 5);
                    SyncVisibility();
                }
            };
            core.Navigate(origin.AbsoluteUri);
        } catch (Exception error) {
            LogError(error.ToString());
            Dispose();
        }
    }

    private void CloseWhenIdle(object sender, EventArgs args)
    {
        Application.Idle -= CloseWhenIdle;
        Dispose();
    }

    private void SyncVisibility()
    {
        if (controller == null) return;
        controller.IsVisible = IsWindowVisible(parent);
        if (controller.IsVisible)
            controller.MoveFocus(CoreWebView2MoveFocusReason.Programmatic);
    }

    private async void DispatchAction(int action)
    {
        if (controller == null || !controller.IsVisible || action < 0 || action >= Actions.Length) return;
        try {
            await controller.CoreWebView2.ExecuteScriptAsync(action == 0
                ? "window.dispatchEvent(new Event('stage-builder-resumed'))"
                : "window.StageBuilder?.controller('" + Actions[action] + "')");
        } catch (Exception error) {
            if (!disposed) LogError(error.Message);
        }
    }

    protected override void WndProc(ref Message message)
    {
        if (message.Msg == SyncStudioVisibility) SyncVisibility();
        if (message.Msg == StudioAction) DispatchAction(unchecked((int)message.WParam.ToInt64()));
        if (message.Msg == WM_SETFOCUS && controller != null && controller.IsVisible)
            controller.MoveFocus(CoreWebView2MoveFocusReason.Programmatic);
        if (message.Msg == WM_DESTROY) Application.ExitThread();
        base.WndProc(ref message);
    }

    public void Dispose()
    {
        if (disposed) return;
        disposed = true;
        layout.Dispose();
        if (controller != null) { controller.Close(); controller = null; }
        if (Handle != IntPtr.Zero) DestroyHandle();
        Application.ExitThread();
    }

    [STAThread]
    private static int Main(string[] args)
    {
        Uri url;
        long raw;
        uint expected, actual;
        if (args.Length != 3 || !Uri.TryCreate(args[0], UriKind.Absolute, out url) ||
            url.Scheme != "http" || url.Host != "127.0.0.1" || url.IsDefaultPort || url.UserInfo.Length != 0 ||
            !Int64.TryParse(args[1], NumberStyles.None, CultureInfo.InvariantCulture, out raw) || raw <= 0 ||
            !UInt32.TryParse(args[2], out expected)) return 2;
        var parent = new IntPtr(raw);
        if (GetWindowThreadProcessId(parent, out actual) == 0 || actual != expected) return 2;
        SetThreadDpiAwarenessContext(GetWindowDpiAwarenessContext(parent));
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        System.Threading.SynchronizationContext.SetSynchronizationContext(new WindowsFormsSynchronizationContext());
        using (var studio = new StageStudio(parent, actual, url)) {
            Application.Idle += studio.OpenEditor;
            Application.Run();
            return studio.exitCode;
        }
    }
}
