using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

sealed partial class Desktop : Form, IMessageFilter {
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] static extern int GetWindowLong(IntPtr h, int index);
    [DllImport("user32.dll")] static extern int SetWindowLong(IntPtr h, int index, int value);
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);

    [DllImport("user32.dll")] static extern IntPtr WindowFromPoint(Point point);
    [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr window, uint flags);

    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr window);
    [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr window, int command);

    readonly string root = AppDomain.CurrentDomain.BaseDirectory;
    readonly Process backend = new Process();
    sealed class PassiveForm : Form {
        public Func<Message, bool> MediaCommand;
        protected override void WndProc(ref Message message) {
            if (MediaCommand != null && MediaCommand(message)) { message.Result = (IntPtr)1; return; }
            base.WndProc(ref message);
        }
        protected override bool ShowWithoutActivation { get { return true; } }
    }
    [DllImport("user32.dll", SetLastError=true)]
    static extern bool SetLayeredWindowAttributes(IntPtr hwnd, int key, byte alpha, uint flags);
    sealed class StagePanel : Panel {
        protected override void CreateHandle() {
            base.CreateHandle();
            // The region is authoritative. A host that accepts layered children
            // can additionally key out the corners of the painted rectangles.
            int style = GetWindowLong(Handle, -20);
            SetWindowLong(Handle, -20, style | 0x80000);
            if (!SetLayeredWindowAttributes(Handle, ColorTranslator.ToWin32(BackColor), 255, 1))
                SetWindowLong(Handle, -20, style);
        }
    }
    readonly StagePanel stage = new StagePanel { Dock=DockStyle.Fill, Visible=false };
    readonly Panel mpvHost = new Panel { Dock=DockStyle.Fill, BackColor=Color.Black };
    readonly PassiveForm playback = new PassiveForm { Text="KaraHime", BackColor=Color.Black, StartPosition=FormStartPosition.Manual };
    readonly Panel video = new Panel { Dock=DockStyle.Fill, BackColor=Color.Black };
    readonly SplitContainer layout = new SplitContainer { Dock=DockStyle.Fill, Panel1Collapsed=true, FixedPanel=FixedPanel.Panel2 };
    readonly Panel controllerHost = new Panel();
    Rectangle separateBounds, combinedBounds;
    FormWindowState combinedState;
    int controllerWidth;
    FormWindowState separateState;
    int[] scoreBounds = new int[0];
    bool clipChanged = true;
    Rectangle toolbarBounds;
    bool? combined;
    readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer {Interval=100};
    // A dark key avoids a bright fringe on antialiased score graphics.
    readonly Color key = Color.FromArgb(16, 11, 31);
    CoreWebView2 stageCore, controllerCore;
    bool interactive, fullscreen;
    Point lastPointer;
    Rectangle playbackBounds;
    FormWindowState priorState;
    readonly TaskCompletionSource<int> ready = new TaskCompletionSource<int>();
    string origin;
    bool closing, started;

    [STAThread]
    static void Main(string[] args) {
        SetProcessDPIAware();
        bool first;
        Desktop app;
        using (var mutex = new Mutex(true, @"Local\KaraHime.Windows.Test", out first)) {
            if (args.Length == 1 && (args[0] == "--uninstall" || args[0] == "--uninstall-silent")) {
                Environment.ExitCode = first ? Uninstall(args[0] == "--uninstall-silent") : 1;
                return;
            }
            if (!first) {
                foreach (var p in Process.GetProcessesByName("KaraHime"))
                    if (p.MainWindowHandle != IntPtr.Zero) {
                        if (IsIconic(p.MainWindowHandle)) ShowWindow(p.MainWindowHandle, 9); // SW_RESTORE
                        SetForegroundWindow(p.MainWindowHandle);
                    }
                return;
            }
            Application.EnableVisualStyles();
            app = new Desktop();
            app.Shown += delegate {
                app.updateTimer.Tick += delegate { app.CheckUpdate(UpdateCheck.Background); };
                app.updateTimer.Start();
            };
            Application.Run(app);
            app.FinishReset();
        }
        if (app.installer != null) {
            using (app.installer) {
                try {
                    Process.Start(new ProcessStartInfo(app.installer.Name,
                        "/SILENT /NORESTART /KARAHIMEUPDATE=1 /DIR=\"" + app.root.TrimEnd('\\') + "\"") {UseShellExecute=false});
                } catch (Exception ex) {
                    app.Notice("无法启动安装程序。\n" + ex.Message, "Could not launch the installer.\n" + ex.Message);
                }
            }
        }
    }

    readonly float scale;
    int Px(int value) { return (int)Math.Round(value * scale); }
    Size MinimumWindow(int width) { return new Size(Px(width), Px(480)); }

    Desktop() {
        Directory.SetCurrentDirectory(root);
        Text = "KaraHime";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        BackColor = Color.FromArgb(18, 14, 35);
        var area = Screen.PrimaryScreen.WorkingArea;
        using (var graphics = Graphics.FromHwnd(IntPtr.Zero))
            scale = Math.Min(graphics.DpiX / 96f, Math.Min(area.Width / 800f, area.Height / 480f));
        StartPosition = FormStartPosition.Manual;
        MinimumSize = MinimumWindow(460);
        int width = Math.Max(Px(600), Math.Min(Px(720), area.Width / 2));
        int height = Math.Min(Px(830), area.Height);
        Bounds = new Rectangle(area.Right-width, area.Y+(area.Height-height)/2, width, height);
        WindowState = FormWindowState.Maximized;
        playback.Bounds = area;
        playback.Icon = Icon;
        playback.MediaCommand = MediaCommand;
        playback.Controls.Add(video);
        playback.FormClosing += delegate(object o, FormClosingEventArgs e) {
            if (!closing && e.CloseReason == CloseReason.UserClosing) {
                e.Cancel = true;
                if (fullscreen) ToggleFullscreen();
                else playback.WindowState = FormWindowState.Minimized;
            }
        };
        Controls.Add(status);
        // Reparent the whole stack. mpv owns only its child HWND, never the overlay.
        video.Controls.Add(mpvHost);
        video.Controls.Add(stage);
        stage.BringToFront();
        // WinForms skips hidden docked controls. Keep the WebView sized for its first score frame.
        video.ClientSizeChanged += delegate {
            if (!stage.Visible && !stage.IsDisposed) stage.Bounds = video.ClientRectangle;
        };
        stage.BackColor = key;
        stage.HandleCreated += delegate {
            ClickThrough(!interactive && toolbarBounds.IsEmpty);
        };
        Shown += Start;
        FormClosing += Stop;
    }

    async void Start(object sender, EventArgs args) {
        try {
            Directory.CreateDirectory(@"data\controller");
            using (File.Open(@"data\controller\setup.lock", FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None))
                await PrepareRuntime();
            if (closing) return;
            var info = new ProcessStartInfo(@"runtime\python\python.exe", "-X utf8 -u -m karoki.windows_desktop");
            info.WorkingDirectory = root;
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.RedirectStandardOutput = info.RedirectStandardError = info.RedirectStandardInput = true;
            info.EnvironmentVariables["PATH"] = Path.Combine(root, @"runtime\bin") + ";" + Environment.GetEnvironmentVariable("PATH");
            info.EnvironmentVariables["PLAYWRIGHT_BROWSERS_PATH"] = Path.Combine(root, @"runtime\browsers");
            // Move this panel between forms without ever restarting mpv.
            info.EnvironmentVariables["KARAHIME_VIDEO_HWND"] = mpvHost.Handle.ToInt64().ToString();
            backend.StartInfo = info;
            backend.EnableRaisingEvents = true;
            backend.Exited += delegate { ready.TrySetResult(0); };
            backend.OutputDataReceived += delegate(object o, DataReceivedEventArgs e) {
                int n;
                if (e.Data != null && e.Data.StartsWith("READY ") && int.TryParse(e.Data.Substring(6), out n))
                    ready.TrySetResult(n);
            };
            backend.ErrorDataReceived += delegate(object o, DataReceivedEventArgs e) {
                if (e.Data != null) try { File.AppendAllText(@"data\controller\startup.log", e.Data + Environment.NewLine); } catch (IOException) {}
            };
            started = backend.Start();
            backend.BeginOutputReadLine();
            backend.BeginErrorReadLine();
            var env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(root, @"data\webview"),
                new CoreWebView2EnvironmentOptions("--autoplay-policy=no-user-gesture-required"));
            await Task.WhenAny(ready.Task, Task.Delay(60000));
            if (closing) return;
            if (!ready.Task.IsCompleted || ready.Task.Result == 0) throw new Exception("The local controller did not start.");
            origin = "http://127.0.0.1:" + ready.Task.Result + "/";
            Controls.Add(layout);
            layout.BringToFront();
            // Keep the same WebView parent while the splitter collapses and expands.
            Controls.Add(controllerHost);
            controllerHost.BringToFront();
            ClientSizeChanged += SizeController;
            layout.Panel2.SizeChanged += SizeController;
            layout.Panel2.LocationChanged += SizeController;
            SizeController(null, EventArgs.Empty);
            await Browser(controllerHost, env, "");
            if (closing) return;
            // Both views must share a profile for the playback controls' BroadcastChannel.
            await Browser(stage, env, "stage.html");
            Application.AddMessageFilter(this);
            timer.Tick += TrackPlayer;
            timer.Start();
        } catch (Exception ex) {
            if (closing) return;
            Console.Error.WriteLine(ex);
            MessageBox.Show(this, ex.Message + "\nLogs: " + Path.Combine(root, @"data\controller"), Text, MessageBoxButtons.OK, MessageBoxIcon.Error);
            Close();
        }
    }

    async Task Browser(Control form, CoreWebView2Environment env, string path) {
        var view = new WebView2 { Dock=DockStyle.Fill, DefaultBackgroundColor=form == stage ? Color.Transparent : form.BackColor };
        form.Controls.Add(view);
        view.BringToFront();
        // The transparent stage starts hidden, so WinForms has not created its HWND yet.
        var handle = view.Handle;
        await view.EnsureCoreWebView2Async(env);
        var core = view.CoreWebView2;
        core.Settings.AreDevToolsEnabled = false;
        core.Settings.AreDefaultContextMenusEnabled = false;
        core.NavigationStarting += delegate(object o, CoreWebView2NavigationStartingEventArgs e) {
            e.Cancel = !e.Uri.StartsWith(origin, StringComparison.Ordinal);
            const string support = "mailto:support@karahime.space";
            if (form != stage && e.IsUserInitiated && core.Source == origin &&
                    (e.Uri == support || e.Uri.StartsWith(support + "?", StringComparison.Ordinal))) {
                try { Process.Start(new ProcessStartInfo(e.Uri) {UseShellExecute=true}); }
                catch (System.ComponentModel.Win32Exception) { /* The page also offers Copy Email. */ }
            }
        };
        core.NewWindowRequested += delegate(object o, CoreWebView2NewWindowRequestedEventArgs e) {
            e.Handled = true;
            Uri link;
            if (Uri.TryCreate(e.Uri, UriKind.Absolute, out link) && link.Scheme == "https")
                Process.Start(new ProcessStartInfo(link.AbsoluteUri) {UseShellExecute=true});
        };
        string expected = origin + path;
        await core.AddScriptToExecuteOnDocumentCreatedAsync(
            "if (window === window.top && location.href === '" + expected + "') {\n" +
            File.ReadAllText(Path.Combine(root, "controls.js")) + "\n}");
        int retries = 0;
        bool firstNavigation = true;
        core.NavigationCompleted += async delegate(object sender, CoreWebView2NavigationCompletedEventArgs args) {
            if (args.IsSuccess) {
                retries = 0;
                if (form != stage && updateTimer.Enabled && core.Source == origin) {
                    CheckUpdate(firstNavigation ? UpdateCheck.Startup : UpdateCheck.Background);
                    firstNavigation = false;
                }
                return;
            }
            if (args.WebErrorStatus == CoreWebView2WebErrorStatus.OperationCanceled || ++retries > 3) return;
            await Task.Delay(500 * retries);
            if (!closing && !view.IsDisposed && retries > 0) core.Navigate(expected);
        };
        core.ProcessFailed += delegate(object sender, CoreWebView2ProcessFailedEventArgs args) {
            if (!closing && args.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessExited)
                core.Reload();
        };
        if (form == stage) {
            stageCore = core;
            core.NavigationStarting += delegate(object sender, CoreWebView2NavigationStartingEventArgs e) {
                if (closing || e.Cancel) return;
                interactive = false;
                scoreBounds = new int[0];
                clipChanged = true;
                toolbarBounds = Rectangle.Empty;
                stage.Hide();
                ClickThrough(true);
            };
            core.WebMessageReceived += delegate(object o, CoreWebView2WebMessageReceivedEventArgs e) {
                if (closing || e.Source != expected) return;
                if (e.WebMessageAsJson.StartsWith("{", StringComparison.Ordinal)) {
                    var message = new System.Web.Script.Serialization.JavaScriptSerializer()
                        .Deserialize<System.Collections.Generic.Dictionary<string, int[]>>(e.WebMessageAsJson);
                    int[] boxes;
                    if (message.TryGetValue("score", out boxes) && boxes.Length <= 12 && boxes.Length % 4 == 0) {
                        scoreBounds = boxes;
                        clipChanged = true;
                    }
                    return;
                }
                clipChanged = true;
                if (e.WebMessageAsJson.StartsWith("[", StringComparison.Ordinal) && !interactive) {
                    var box = new System.Web.Script.Serialization.JavaScriptSerializer().Deserialize<int[]>(e.WebMessageAsJson);
                    if (box.Length == 4) {
                        toolbarBounds = new Rectangle(box[0], box[1], box[2], box[3]);
                        ClickThrough(false);
                    }
                    return;
                }
                switch (e.WebMessageAsJson) {
                    case "true": interactive = true; toolbarBounds = Rectangle.Empty; stageCore.PostWebMessageAsString("hide"); ClickThrough(false); break;
                    case "false": interactive = false; ClickThrough(true); break;
                    case "\"toolbar-off\"": toolbarBounds = Rectangle.Empty; ClickThrough(!interactive); break;
                    case "\"fullscreen\"": ToggleFullscreen(); break;
                }
            };
            ClickThrough(true);
        } else {
            controllerCore = core;
            await core.AddScriptToExecuteOnDocumentCreatedAsync(
                "if (window === window.top && location.origin === '" + origin.TrimEnd('/') +
                "') {window.karahimeNativeWindow=true; window.karahimeWindows=true; window.karahimeLocalReset=true;}");
            core.WebMessageReceived += delegate(object o, CoreWebView2WebMessageReceivedEventArgs e) {
                if (closing || e.Source != origin) return;
                if (e.WebMessageAsJson == "\"check-for-updates\"") BeginInvoke(new Action(delegate { CheckUpdate(UpdateCheck.Manual); }));
                foreach (string level in new[] {"downloads", "all", "signout"})
                    if (e.WebMessageAsJson == "\"reset-" + level + "\"")
                        BeginInvoke(new Action(delegate { Reset(level); }));
                if (e.WebMessageAsJson == "\"split\"") SetLayout(true);
                if (e.WebMessageAsJson == "\"separate\"") SetLayout(false);
            };
        }
        core.Navigate(origin + path);
    }

    void ClickThrough(bool enabled) {
        int style = GetWindowLong(stage.Handle, -20);
        SetWindowLong(stage.Handle, -20, enabled ? style | 32 : style & ~32);
    }

    // WM_APPCOMMAND bubbles from either host. Use the same guarded actions as the toolbar.
    bool MediaCommand(Message message) {
        if (message.Msg != 0x319 || closing || controllerCore == null || controllerCore.Source != origin) return false;
        int action = (int)((message.LParam.ToInt64() >> 16) & 0xfff);
        string name = action == 11 ? "skip" : action == 14 ? "toggle" :
                      action == 46 ? "play" : action == 47 ? "pause" : null;
        if (name == null) return false;
        controllerCore.PostWebMessageAsString(name);
        return true;
    }

    protected override void WndProc(ref Message message) {
        if (MediaCommand(message)) { message.Result = (IntPtr)1; return; }
        base.WndProc(ref message);
    }

    public bool PreFilterMessage(ref Message msg) {
        if (closing || msg.Msg != 0x100 || Control.ModifierKeys != Keys.None) return false;
        var key = (Keys)msg.WParam.ToInt32();
        if (key != Keys.F11 && !(fullscreen && key == Keys.Escape)) return false;
        if ((msg.LParam.ToInt64() & (1L << 30)) != 0) return true;
        ToggleFullscreen();
        return true;
    }

    void ToggleFullscreen() {
        if (combined == null || closing) return;
        if (!fullscreen) {
            var screen = Screen.FromControl(video);
            priorState = playback.WindowState;
            playbackBounds = priorState == FormWindowState.Normal ? playback.Bounds : playback.RestoreBounds;
            playback.WindowState = FormWindowState.Normal;
            if (combined == true) playback.Controls.Add(video);
            playback.FormBorderStyle = FormBorderStyle.None;
            playback.Bounds = screen.Bounds;
            playback.Show();
            if (playback.Opacity > 0) playback.BringToFront();
        } else {
            playback.FormBorderStyle = FormBorderStyle.Sizable;
            playback.Bounds = playbackBounds;
            if (combined == true) {
                layout.Panel1.Controls.Add(video);
                playback.Hide();
            }
            playback.WindowState = priorState;
        }
        fullscreen = !fullscreen;
        if (!interactive && stageCore != null) stageCore.PostWebMessageAsString(fullscreen ? "full" : "window");
    }

    bool switchingLayout;

    void SizeController(object sender, EventArgs args) {
        if (switchingLayout) return;
        if (closing || WindowState == FormWindowState.Minimized) return;
        controllerHost.Bounds = layout.Panel1Collapsed ? ClientRectangle : layout.Panel2.Bounds;
    }

    void SetLayout(bool join) {
        if (combined == join) return;
        // Do not resize WebView2 to intermediate splitter or minimum-size bounds.
        switchingLayout = true;
        if (fullscreen) ToggleFullscreen();
        if (join) {
            separateState = WindowState;
            separateBounds = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
            var area = Screen.FromControl(this).WorkingArea;
            MinimumSize = MinimumWindow(800);
            if (!combinedBounds.IsEmpty) {
                WindowState = FormWindowState.Normal;
                Bounds = Screen.AllScreens.Any(screen => screen.WorkingArea.IntersectsWith(combinedBounds))
                    ? combinedBounds : new Rectangle(Location, combinedBounds.Size);
                WindowState = combinedState;
            } else if (WindowState == FormWindowState.Normal) {
                int width = Math.Min(area.Width, Math.Max(Px(1100), area.Width * 4 / 5));
                Bounds = new Rectangle(area.X+(area.Width-width)/2, Top, width, Height);
            }
            layout.Panel1Collapsed = false;
            layout.SplitterDistance = layout.Width - (controllerWidth > 0
                ? Math.Min(controllerWidth, layout.Width - Px(300) - layout.SplitterWidth)
                : Math.Min(Px(460), layout.Width / 2));
            layout.Panel1MinSize = Px(300);
            layout.Panel2MinSize = Px(360);
            layout.Panel1.Controls.Add(video);
            playback.Hide();
        } else {
            if (combined == true) {
                combinedState = WindowState;
                combinedBounds = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
                controllerWidth = layout.Width - layout.SplitterDistance;
                playback.Controls.Add(video);
                layout.Panel1Collapsed = true;
                MinimumSize = MinimumWindow(460);
                if (WindowState != separateState || separateState == FormWindowState.Normal || RestoreBounds != separateBounds) {
                    WindowState = FormWindowState.Normal;
                    Bounds = separateBounds;
                    WindowState = separateState;
                }
            }
            if (playback.WindowState == FormWindowState.Minimized) playback.WindowState = FormWindowState.Normal;
            playback.Show();
            if (Opacity > 0) BringToFront();
        }
        combined = join;
        switchingLayout = false;
        SizeController(null, EventArgs.Empty);
    }

    void TrackPlayer(object o, EventArgs e) {
        if (backend.HasExited) { Close(); return; }
        if (stage.IsDisposed) return;
        Form window = video.FindForm();
        if (!video.Visible || window == null || window.WindowState == FormWindowState.Minimized) {
            stage.Hide();
            return;
        }
        var bounds = video.RectangleToScreen(video.ClientRectangle);
        var pointer = Cursor.Position;
        if (!interactive && pointer != lastPointer && bounds.Contains(pointer)) {
            var hit = GetAncestor(WindowFromPoint(pointer), 2); // GA_ROOT
            if (hit == window.Handle)
                stageCore.PostWebMessageAsString(fullscreen ? "full" : "window");
        }
        if (!interactive && !toolbarBounds.IsEmpty && !bounds.Contains(pointer) && bounds.Contains(lastPointer)) {
            stageCore.PostWebMessageAsString("hide");
            toolbarBounds = Rectangle.Empty;
            clipChanged = true;
            ClickThrough(true);
        }
        lastPointer = pointer;
        // Only learn mode needs the entire interactive surface. Keep the player
        // visible between the score lane, line result, hints and floating toolbar.
        if (clipChanged) {
            Region clip = null;
            if (!interactive) {
                clip = new Region(toolbarBounds);
                for (int i=0; i<scoreBounds.Length; i+=4)
                    clip.Union(new Rectangle(scoreBounds[i], scoreBounds[i+1], scoreBounds[i+2], scoreBounds[i+3]));
            }
            stage.Region = clip;
            clipChanged = false;
        }
        if (interactive || scoreBounds.Length > 0 || !toolbarBounds.IsEmpty) {
            if (!stage.Visible) stage.Show();
        } else if (stage.Visible) stage.Hide();
    }

    async void Stop(object o, FormClosingEventArgs e) {
        if (signingOut) { e.Cancel = true; return; }
        if (closing) return;
        closing = true;
        updateTimer.Stop();
        Application.RemoveMessageFilter(this);
        CancelSetup();
        timer.Stop();
        stage.Dispose();
        if (!started || backend.HasExited) { playback.Dispose(); return; }
        e.Cancel = true;
        Hide();
        backend.StandardInput.Close();
        await Task.Run(delegate {
            if (!backend.WaitForExit(10000)) try { backend.Kill(); } catch (InvalidOperationException) {}
        });
        playback.Dispose();
        Close();
    }
}
