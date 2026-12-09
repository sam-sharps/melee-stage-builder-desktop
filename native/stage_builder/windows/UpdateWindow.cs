using System;
using System.Drawing;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

internal sealed class UpdateWindow : Form
{
    readonly Label status = new Label();
    readonly ProgressBar progress = new ProgressBar();
    readonly Button play = new Button();
    readonly CancellationTokenSource stop = new CancellationTokenSource();
    bool finished, installing;

    UpdateWindow()
    {
        Text = "Melee Stage Builder";
        StartPosition = FormStartPosition.CenterScreen;
        FormBorderStyle = FormBorderStyle.FixedDialog; MaximizeBox = false;
        AutoScaleMode = AutoScaleMode.Font; Font = SystemFonts.MessageBoxFont;
        ClientSize = new Size(380,118);
        status.SetBounds(16,16,348,24); status.Text = "Preparing update…";
        progress.SetBounds(16,44,348,18); progress.Style = ProgressBarStyle.Marquee;
        play.SetBounds(220,78,144,26); play.Text = "Play installed version";
        play.Click += delegate { if (!installing) { play.Enabled=false; stop.Cancel(); } };
        FormClosing += delegate(object sender, FormClosingEventArgs e) {
            if (!finished) { e.Cancel = true; if (!installing) stop.Cancel(); }
        };
        Controls.AddRange(new Control[]{status,progress,play});
    }

    internal static void Run(Action<Action<string,int>,CancellationToken> update)
    {
        Application.EnableVisualStyles();
        using (var window = new UpdateWindow()) {
            Exception failure=null;
            window.Shown += delegate {
                Task.Factory.StartNew(delegate {
                    try { update(delegate(string message,int value) {
                        window.Invoke((Action)delegate {
                            window.status.Text=message;
                            window.installing=message.StartsWith("Installing",StringComparison.Ordinal);
                            window.play.Enabled=!window.installing && !window.stop.IsCancellationRequested;
                            window.progress.Style=value<0 ? ProgressBarStyle.Marquee : ProgressBarStyle.Continuous;
                            if(value>=0) window.progress.Value=value;
                        });
                    },window.stop.Token); } catch(Exception ex) { failure=ex; }
                    finally { window.BeginInvoke((Action)delegate {window.finished=true; window.Close();}); }
                });
            };
            Application.Run(window);
            window.stop.Dispose();
            if(failure!=null) throw failure;
        }
    }
}
