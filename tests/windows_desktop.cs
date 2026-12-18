// This entry point is compiled only on the test runner. It exercises the production
// startup and close handlers without taking focus or presenting an alert.
using System;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Windows.Forms;
using System.Threading.Tasks;
using Microsoft.Web.WebView2.WinForms;

static class MessageBox {
    public static int Confirmations;
    public static DialogResult Show(Form owner, string message, string title, MessageBoxButtons buttons, MessageBoxIcon icon, MessageBoxDefaultButton choice) {
        if (choice != MessageBoxDefaultButton.Button2) throw new Exception("Unsafe default");
        Confirmations++;
        return DialogResult.No;
    }
    public static void Show(Form owner, string message, string title, MessageBoxButtons buttons, MessageBoxIcon icon) {
        Console.Error.WriteLine(message);
        Environment.Exit(2);
    }
}

static class DesktopTest {
    [System.Runtime.InteropServices.DllImport("user32.dll")]
    static extern IntPtr GetWindow(IntPtr window, uint command);

    [System.Runtime.InteropServices.DllImport("user32.dll")]
    static extern uint GetWindowThreadProcessId(IntPtr window, out uint pid);

    static void CaptureIdle(IntPtr child, string language) {
        uint pid;
        GetWindowThreadProcessId(child, out pid);
        using (var process = new System.Management.ManagementObject("Win32_Process.Handle='" + pid + "'")) {
            var match = System.Text.RegularExpressions.Regex.Match((string)process["CommandLine"], "karahime-[a-f0-9]{32}");
            if (!match.Success) throw new Exception("Missing test player pipe");
            var path = System.IO.Path.Combine(Environment.GetEnvironmentVariable("RUNNER_TEMP") ?? System.IO.Path.GetTempPath(), "setup-idle.jpg");
            var json = new System.Web.Script.Serialization.JavaScriptSerializer();
            using (var pipe = new System.IO.Pipes.NamedPipeClientStream(".", match.Value, System.IO.Pipes.PipeDirection.InOut)) {
                pipe.Connect(5000);
                var reader = new System.IO.StreamReader(pipe);
                var writer = new System.IO.StreamWriter(pipe, new System.Text.UTF8Encoding(false)) {AutoFlush=true};
                foreach (var command in new[] {new[] {"get_property", "path"}, new[] {"screenshot-to-file", path, "video"}}) {
                    writer.WriteLine(json.Serialize(new {command=command, request_id=9}));
                    for (;;) {
                        var result = json.Deserialize<System.Collections.Generic.Dictionary<string, object>>(reader.ReadLine());
                        if (!result.ContainsKey("request_id")) continue;
                        if ((string)result["error"] != "success") throw new Exception("Idle frame failed: " + result["error"]);
                        if (command.Length == 2 && !((string)result["data"]).EndsWith("idle-stage-" + language + ".jpg"))
                            throw new Exception("Unexpected idle image " + result["data"]);
                        break;
                    }
                }
            }
            if (new System.IO.FileInfo(path).Length < 10000) throw new Exception("Empty idle frame");
        }
    }

    static object Field(Form form, string name) {
        return typeof(Desktop).GetField(name,BindingFlags.NonPublic | BindingFlags.Instance).GetValue(form);
    }

    static string failure = "The controller closed before both WebViews loaded.";

    static void CaptureSetup(Button action, string name, params Button[] buttons) {
        var panel = action.Parent;
        foreach (var button in buttons) {
            if (!button.Enabled || button.FlatStyle != FlatStyle.Flat ||
                Math.Abs(button.ForeColor.GetBrightness() - button.BackColor.GetBrightness()) < 0.45 ||
                !panel.ClientRectangle.Contains(button.Bounds))
                throw new Exception("Unreadable setup button: " + button.Text);
        }
        using (var image = new Bitmap(panel.Width, panel.Height)) {
            panel.DrawToBitmap(image, panel.ClientRectangle);
            image.Save(System.IO.Path.Combine(Environment.GetEnvironmentVariable("RUNNER_TEMP") ?? System.IO.Path.GetTempPath(), "setup-" + name + ".png"),
                System.Drawing.Imaging.ImageFormat.Png);
        }
    }

    static void CheckMaintenance(string manifest, string installer) {
        string hash;
        var feed = File.ReadAllText(manifest);
        var version = Desktop.ReadFeed(feed, out hash);
        if (version.ToString(3) != File.ReadAllText("windows-version.txt").Trim()) throw new Exception("Version mismatch");
        if (Path.GetFileName(installer) != "KaraHime-" + version.ToString() + "-Windows-x64-Setup.exe")
            throw new Exception("Update file mismatch");
        using (Desktop.VerifiedInstaller(installer, hash)) {}
        try { Desktop.VerifiedInstaller(installer, new string('0', 64)); throw new Exception("Accepted tampered installer"); }
        catch (InvalidDataException) {}
        try { Desktop.ReadFeed(feed + " unexpected", out hash); throw new Exception("Accepted invalid feed"); }
        catch (InvalidDataException) {}
        string dir = Path.Combine(Path.GetTempPath(), Guid.NewGuid().ToString());
        Directory.CreateDirectory(Path.Combine(dir, @"data\controller"));
        Directory.CreateDirectory(Path.Combine(dir, @"runtime\bin"));
        Directory.CreateDirectory(Path.Combine(dir, @"data\media"));
        File.WriteAllText(Path.Combine(dir, @"data\controller\queue.sqlite"), "history");
        File.WriteAllText(Path.Combine(dir, @"runtime\bin\microphone.exe"), "bundled");
        File.WriteAllText(Path.Combine(dir, @"runtime\bin\mpv.exe"), "downloaded");
        Desktop.RemoveLocal(dir, "downloads");
        if (!File.Exists(Path.Combine(dir, @"data\controller\queue.sqlite")) || Directory.Exists(Path.Combine(dir, @"data\media")) ||
            File.Exists(Path.Combine(dir, @"runtime\bin\mpv.exe"))) throw new Exception("Download reset failed");
        foreach (bool chinese in new[] { false, true }) {
            var newer = new Version(version.Major, version.Minor, version.Build + 1);
            if (Desktop.UpdateDialog(Desktop.UpdateCheck.Startup, version, chinese) != null ||
                Desktop.UpdateDialog(Desktop.UpdateCheck.Background, newer, chinese) != null)
                throw new Exception("Unexpected automatic update prompt");
            string notes = "KaraHime " + newer + Environment.NewLine + (chinese ? "更新记录" : "Release notes");
            using (var dialog = Desktop.UpdateDialog(Desktop.UpdateCheck.Manual, newer, chinese, notes)) {
                var box = (TextBox)dialog.Controls[0].Controls[2];
                if (!box.ReadOnly || !box.Multiline || box.ScrollBars != ScrollBars.Vertical || box.Text != notes)
                    throw new Exception("Missing scrollable release notes");
            }
            foreach (var check in new[] { Desktop.UpdateCheck.Startup, Desktop.UpdateCheck.Manual }) {
                using (var dialog = Desktop.UpdateDialog(check, newer, chinese)) {
                    if (dialog == null || dialog.StartPosition != FormStartPosition.CenterParent ||
                        !dialog.Controls[0].Controls[0].Text.Contains(newer.ToString()) ||
                        !dialog.Controls[0].Controls[1].Text.Contains(version.ToString()) ||
                        ((Button)dialog.AcceptButton).Text != (chinese ? "下载更新" : "Download Update") ||
                        ((Button)dialog.CancelButton).Text != (chinese ? "稍后再说" : "Later"))
                        throw new Exception("Missing update details or actions");
                    // Exercise the buttons without presenting a dialog on the runner.
                    var click = typeof(Button).GetMethod("OnClick", BindingFlags.Instance | BindingFlags.NonPublic);
                    click.Invoke(dialog.CancelButton, new object[] { EventArgs.Empty });
                    if (dialog.DialogResult != DialogResult.Cancel) throw new Exception("Could not defer update");
                    click.Invoke(dialog.AcceptButton, new object[] { EventArgs.Empty });
                    if (dialog.DialogResult != DialogResult.OK) throw new Exception("Could not accept update");
                }
            }
            CheckBox erase;
            using (var dialog = Desktop.UninstallDialog(chinese, out erase)) {
                if (erase.Checked || dialog.CancelButton == null || dialog.AcceptButton != dialog.CancelButton)
                    throw new Exception("Uninstall must preserve personal data by default");
            }
        }
        string[] personal = { @"data\recordings\take.wav", @"data\app-preferences.json", @"data\controller\queue.sqlite" };
        string[] stale = { @"data\webview\profile", @"data\probes\search.json", @"data\assets\cloud\result.json",
            @"data\controller\windows.log", @"data\controller\logs\diagnostic.log", @"data\controller\subscription-entitlement.json" };
        foreach (var paths in new[] { personal, stale }) foreach (var relative in paths) {
            string path = Path.Combine(dir, relative);
            Directory.CreateDirectory(Path.GetDirectoryName(path));
            File.WriteAllText(path, "fixture");
        }
        Desktop.RemoveLocal(dir, "uninstall");
        foreach (var relative in stale)
            if (File.Exists(Path.Combine(dir, relative))) throw new Exception("Uninstall left " + relative);
        foreach (var relative in personal)
            if (File.ReadAllText(Path.Combine(dir, relative)) != "fixture") throw new Exception("Uninstall removed " + relative);
        Desktop.RemoveLocal(dir, "all");
        if (Directory.Exists(Path.Combine(dir, "data")) || !File.Exists(Path.Combine(dir, @"runtime\bin\microphone.exe")))
            throw new Exception("Full reset failed");
        Directory.Delete(dir, true);
    }

    [STAThread]
    static int Main(string[] args) {
        if (args.Length == 3 && args[0] == "maintenance") { CheckMaintenance(args[1], args[2]); return 0; }
        if (args.Length == 1 && args[0] == "clear-downloads") {
            string dir = Path.GetFullPath(Environment.CurrentDirectory);
            if (!dir.StartsWith(Environment.GetEnvironmentVariable("RUNNER_TEMP") + @"\", StringComparison.OrdinalIgnoreCase))
                throw new Exception("Expected isolated runner fixture");
            Desktop.RemoveLocal(dir, "downloads");
            return 0;
        }
        Environment.SetEnvironmentVariable("KAROKI_CLOUD_URL", "http://127.0.0.1:9");
        Application.SetUnhandledExceptionMode(UnhandledExceptionMode.ThrowException);
        AppDomain.CurrentDomain.UnhandledException += delegate(object sender, UnhandledExceptionEventArgs error) {
            Console.Error.WriteLine(error.ExceptionObject);
            Environment.Exit(2);
        };
        // A blocked UI thread cannot advance the ordinary async polling timeout.
        var watchdog = new System.Threading.Timer(delegate {
            Console.Error.WriteLine("Desktop did not advance: " + failure);
            Environment.Exit(3);
        }, null, 90000, -1);
        Application.EnableVisualStyles();
        var desktop = (Form)Activator.CreateInstance(typeof(Desktop), true);
        if (desktop.WindowState != FormWindowState.Maximized) throw new Exception("Small initial controller");
        desktop.WindowState = FormWindowState.Normal;
        desktop.Opacity = 0;
        desktop.ShowInTaskbar = false;
        desktop.StartPosition = FormStartPosition.Manual;
        desktop.Location = new Point(-30000,-30000);
        var playback = (Form)Field(desktop, "playback");
        playback.Opacity = 0;
        playback.ShowInTaskbar = false;
        playback.Location = desktop.Location;
        playback.LocationChanged += delegate {
            if (playback.Top > -10000) playback.Location = new System.Drawing.Point(-30000, -30000);
        };
        var host = (Panel)Field(desktop, "controllerHost");
        var video = (Panel)Field(desktop, "video");
        var mpvHost = (Panel)Field(desktop, "mpvHost");
        var layout = (SplitContainer)Field(desktop, "layout");
        desktop.Shown += async delegate {
            try {
                var stage = (Panel)Field(desktop, "stage");
                bool mainland = Environment.GetEnvironmentVariable("TEST_MAINLAND") == "yes";
                var language = (Button)Field(desktop, "english");
                var chinese = (Button)Field(desktop, "chinese");
                var mirror = (CheckBox)Field(desktop, "mirror");
                var install = (Button)Field(desktop, "install");
                var cancel = (Button)Field(desktop, "cancel");
                var expectedLanguage = mainland ? "zh" : "en";
                var expectedSources = mainland ? "bilibili" : "youtube,youtube_music";
                var label = (Label)Field(desktop, "status");
                var bar = (ProgressBar)Field(desktop, "progress");
                bool receivedBytes = false, finished = false;
                label.TextChanged += delegate {
                    if (label.Text.Contains(" MB / ") && label.Text.Contains("%")) receivedBytes = true;
                    if (label.Text.Contains("Step 6 of 6") || label.Text.Contains("第 6/6 步")) finished = true;
                };
                bool repair = args.Length > 0;
                if (repair) {
                    for (int i=0; i<150 && install.Parent == null; ++i) await Task.Delay(100);
                    if (install.Parent == null || !mirror.Visible || mirror.Checked != mainland || language.Visible)
                        throw new Exception("Missing component update or lost mirror preference");
                    CaptureSetup(install, "update", install);
                    install.PerformClick();
                } else {
                    if (!language.Visible) throw new Exception("Missing first-run language selection");
                    language.PerformClick();
                    if (mirror.Visible) throw new Exception("Unexpected default mirror in English");
                    CaptureSetup(install, "en", language, chinese, install);
                    chinese.PerformClick();
                    if (!mirror.Visible || mirror.Checked) throw new Exception("Missing opt-in mirror");
                    CaptureSetup(install, "zh", language, chinese, install);
                    if (mainland) mirror.Checked = true;
                    else language.PerformClick();
                    if (!install.Visible) throw new Exception("Missing confirmation");
                    install.PerformClick();
                    if (!cancel.Visible) throw new Exception("Missing cancel button");
                    cancel.PerformClick();
                    var saved = new System.Web.Script.Serialization.JavaScriptSerializer().Deserialize<Desktop.Preferences>(
                        System.IO.File.ReadAllText(@"data\app-preferences.json"));
                    if (saved.language != expectedLanguage || saved.use_china_mirror != mainland || saved.onboarding_complete)
                        throw new Exception("First download cancellation lost setup choices");
                    for (int i=0; i<150 && (install.Parent == null || !install.Visible); ++i) await Task.Delay(100);
                    if (install.Parent == null || !install.Visible || mirror.Checked != mainland) throw new Exception("Cancel lost options");
                    install.PerformClick();
                }
                Size beforeDetach = Size.Empty;
                int step = 0, previousStep = -2;
                Console.WriteLine("Waiting for the controller and stage");
                IntPtr mpv = IntPtr.Zero;
                for (int i=0; i<1440; ++i) {
                    await Task.Delay(500);
                    if (desktop.IsDisposed) return;
                    if (i % 30 == 0) Console.WriteLine("Startup poll " + i + ", layout " + step + ", " + label.Text);
                    if (((Button)Field(desktop, "retry")).Parent != null)
                        throw new Exception(((Label)Field(desktop, "status")).Text);
                    if (host.Controls.Count == 0) {
                        failure = "Preparing desktop: " + label.Text;
                        watchdog.Change(90000, -1);
                        continue;
                    }
                    if (previousStep != step) {
                        previousStep = step;
                        watchdog.Change(45000, -1);
                        Console.WriteLine("Testing layout step " + step);
                    }
                    failure = "Layout " + step + ", stage handle " + stage.IsHandleCreated +
                        ", stage children " + stage.Controls.Count + ", video visible " + video.Visible;
                    var controller = host.Controls[0] as WebView2;
                    if (controller == null || controller.CoreWebView2 == null || stage.Controls.Count == 0) continue;
                    var overlay = (WebView2)stage.Controls[0];
                    if (overlay.CoreWebView2 == null) continue;
                    string main = await controller.ExecuteScriptAsync("!!document.getElementById('search-form') && !document.querySelector('#local-reset').hidden && !document.querySelector('#support-update').hidden && !!window.karahimeWindows && typeof apiRequest === 'function'");
                    string learn = await overlay.ExecuteScriptAsync("!!document.getElementById('stage') && !!document.getElementById('learn')");
                    failure += ", controller ready " + main + ", stage ready " + learn;
                    if (main != "true" || learn != "true") continue;
                    failure = "Desktop step " + step + ", player visible " + playback.Visible +
                        ", mpv child " + GetWindow(mpvHost.Handle, 5);
                    if (repair) {
                        if (await controller.ExecuteScriptAsync("window.karahimePreferences?.isReady() && !document.querySelector('#onboarding-dialog').open") != "true") continue;
                        if (!playback.Visible || video.Parent != playback) continue;
                        controller.CoreWebView2.PostWebMessageAsString("available");
                        controller.CoreWebView2.PostWebMessageAsString("idle");
                        await controller.ExecuteScriptAsync("window.chrome.webview.postMessage('reset-all')");
                        for (int attempt=0; attempt<50 && MessageBox.Confirmations == 0; ++attempt) await Task.Delay(100);
                        if (MessageBox.Confirmations != 1 || desktop.IsDisposed || !File.Exists(@"data\controller\queue.sqlite"))
                            throw new Exception("Canceled reset changed the installation");
                        if (await controller.ExecuteScriptAsync("document.querySelector('#settings-open').classList.contains('update-ready') && document.querySelector('#support-update').getAttribute('aria-busy') === 'false'") != "true")
                            throw new Exception("Missing update notice");
                        failure = null;
                        break;
                    }
                    if (step == 0) {
                        if (await controller.ExecuteScriptAsync("document.querySelector('#onboarding-dialog').open && document.querySelector('#interface-language').value === '" + expectedLanguage + "'") != "true") continue;
                        if (await controller.ExecuteScriptAsync("Array.from(document.querySelectorAll('[name=onboarding-provider]:checked'), x=>x.value).join(',') === '" + expectedSources + "'") != "true")
                            throw new Exception("Wrong default providers");
                        await controller.ExecuteScriptAsync("document.querySelector('#onboarding-continue').click()");
                        step = -1;
                        continue;
                    }
                    if (await controller.ExecuteScriptAsync("!document.querySelector('#onboarding-dialog').open && !!document.querySelector('#presentation-toggle:enabled').offsetWidth") != "true") continue;
                    if (step == -1) {
                        if (video.Parent != layout.Panel1 || playback.Visible)
                            throw new Exception("First launch did not attach the player");
                        await controller.ExecuteScriptAsync("document.querySelector('#presentation-toggle').click()");
                        step = 1;
                        continue;
                    }
                    if (step == 1) {
                        mpv = GetWindow(mpvHost.Handle, 5); // GW_CHILD
                        if (!playback.Visible || mpv == IntPtr.Zero) continue;
                    } else {
                        if (GetWindow(mpvHost.Handle, 5) != mpv) throw new Exception("Lost mpv during switch");
                        if (step % 2 == 0 && (video.Parent != layout.Panel1 || playback.Visible || stage.FindForm() != desktop)) continue;
                        if (step % 2 == 1 && (video.Parent != playback || !playback.Visible || stage.FindForm() != playback)) continue;
                        int width = step % 2 == 1 ? desktop.ClientSize.Width : layout.Panel2.Width;
                        bool wide = step == 5;
                        string matches = "Math.abs(innerWidth*devicePixelRatio-" + width + ")<2 && getComputedStyle(document.querySelector('.nav-rail')).flexDirection==='" + (wide ? "column" : "row") + "'";
                        for (int j=0; j<20 && await controller.ExecuteScriptAsync(matches) != "true"; ++j)
                            await Task.Delay(50);
                        if (controller.Width != width || await controller.ExecuteScriptAsync(matches) != "true")
                            throw new Exception("Stale controller viewport at step " + step + ": " + width + "/" + controller.Width + "/" + await controller.ExecuteScriptAsync("innerWidth"));
                        if (step == 7) {
                            if (stage.Visible) throw new Exception("Blank overlay covering idle mpv");
                            if (video.Parent != playback || !playback.Visible || stage.FindForm() != playback) continue;
                            await Task.Run(delegate { CaptureIdle(mpv, expectedLanguage); });
                            if (!receivedBytes || !finished) throw new Exception("Missing live install progress");
                            if (await overlay.ExecuteScriptAsync("document.querySelectorAll('#player-toolbar button[data-icon]').length") != "6")
                                throw new Exception("Player controls did not synchronize");
                            await overlay.ExecuteScriptAsync(@"window.fixtureScore = () => {
                                Stage.state.scoring = {status:'no_microphone'};
                                paintStage();
                            }; Stage.onFrame.push(fixtureScore); fixtureScore();");
                            for (int j=0; j<40 && (!stage.Visible || stage.Region == null); ++j) await Task.Delay(50);
                            if (!stage.Visible || stage.Region == null || stage.Region.IsVisible(stage.Width/2, stage.Height/2))
                                throw new Exception("Scoring hint covers the video");
                            await overlay.ExecuteScriptAsync("Stage.onFrame.splice(Stage.onFrame.indexOf(fixtureScore),1); Stage.state.scoring={status:'off'}; paintStage();");
                            for (int j=0; j<40 && stage.Visible; ++j) await Task.Delay(50);
                            if (stage.Visible) throw new Exception("Stale score overlay");
                            overlay.CoreWebView2.PostWebMessageAsString("window");
                            for (int j=0; j<40 && (!stage.Visible || stage.Region == null); ++j) await Task.Delay(50);
                            if (!stage.Visible || stage.Region == null || stage.Region.IsVisible(0, 0))
                                throw new Exception("Toolbar covers the video");
                            foreach (bool full in new[] {true, false}) {
                                await overlay.ExecuteScriptAsync("document.querySelector('#player-toolbar button:last-child').click()");
                                for (int j=0; j<40 && (bool)Field(desktop, "fullscreen") != full; ++j) await Task.Delay(50);
                                if ((bool)Field(desktop, "fullscreen") != full || GetWindow(mpvHost.Handle, 5) != mpv)
                                    throw new Exception("Fullscreen switch failed");
                            }
                            var parse = typeof(Desktop).GetMethod("ShowProgress", BindingFlags.NonPublic | BindingFlags.Instance);
                            Action<string> report = line => parse.Invoke(desktop, new object[] {line});
                            report("[SetupStage] 4/6");
                            report("[SetupPart] 3/6 NotoSansCJKsc-Bold");
                            foreach (long bytes in new long[] {0, 999, 123456789, 1234567890}) {
                                report("[Download] {\"downloaded_bytes\":" + bytes + ",\"total_bytes\":1234567890,\"finished\":true}");
                                string[] lines = label.Text.Split('\n');
                                if (lines.Length != 5) throw new Exception("Progress line count changed");
                                foreach (string line in lines) {
                                    if (TextRenderer.MeasureText(line.Trim(), label.Font).Width > 520)
                                        throw new Exception("Progress wraps at minimum width: " + line);
                                }
                            }
                            using (var image = new Bitmap(label.Width, label.Height)) {
                                label.DrawToBitmap(image, label.ClientRectangle);
                                image.Save(System.IO.Path.Combine(Environment.GetEnvironmentVariable("RUNNER_TEMP") ?? System.IO.Path.GetTempPath(), "setup-progress.png"),
                                    System.Drawing.Imaging.ImageFormat.Png);
                            }
                            bar.Value = 0;
                            report("[SetupStage] 2/6");
                            report("[SetupPart] 1/2 uv");
                            report("[Download] {\"downloaded_bytes\":2500000,\"total_bytes\":10000000,\"finished\":false}");
                            if (bar.Value != 18 || !label.Text.Contains("25%") || !label.Text.Contains("1/2 · uv")) throw new Exception("Missing byte progress");
                            report("[SetupPart] 2/2 packages");
                            report("[Download] {\"downloaded_bytes\":2,\"total_bytes\":0,\"finished\":false}");
                            if (bar.Value != 25 || !label.Text.Contains("2/2")) throw new Exception("Progress lost on second part");
                            report("[SetupStage] 3/6");
                            if (bar.Value != 33 || label.Text.Contains("downloaded")) throw new Exception("Stale stage");
                            report("|###| 75%");
                            if (bar.Value != 45) throw new Exception("Missing browser progress");
                            report("[SetupStage] 4/6");
                            report("[SetupPart] 2/6 mpv");
                            report("[Download] {\"downloaded_bytes\":10,\"total_bytes\":10,\"finished\":true}");
                            int previous = bar.Value;
                            report("[SetupPart] 3/6 NotoSansCJKsc-Bold");
                            if (bar.Value != previous || !label.Text.Contains("3/6 · Noto") || label.Text.Contains("100%"))
                                throw new Exception("Progress reset between player and font");
                            failure = null;
                            break;
                        }
                    }
                    if (step == 1) {
                        // Feed the production stage receiver complete song changes. The installed
                        // service is playing its idle image and otherwise publishes idle frames.
                        await overlay.ExecuteScriptAsync(@"window.normalReceive = receive;
                            receive = () => {};
                            window.songFrame = (id, mode) => {
                                const learn = mode === 'learning';
                                normalReceive({item_id:id, t:2, playing:false,
                                  learn: learn ? {status:'ready',item_id:id,line:0,lines:1,steps:[],microphones:1} : null,
                                  scoring: mode === 'off' ? {status:mode} : {status:mode, notes_id:id, channels:[1],
                                    notes:{tuning:0, lines:[{start:1,text:'Test'}],notes:[{line:0,t0:1,t1:4,semi:60}]}}});
                                paintStage();
                                return Stage.state.itemId;
                            };");
                    }
                    if (step >= 1 && step <= 6) {
                        bool learning = step == 3 || step == 4;
                        int song = (step + 1) / 2;
                        if (step == 2 || step == 5) {
                            await overlay.ExecuteScriptAsync("songFrame(" + song + ",'off')");
                            for (int j=0; j<40 && stage.Visible; ++j) await Task.Delay(50);
                            if (stage.Visible) throw new Exception("Score remained after toggle");
                        }
                        string mode = learning ? "learning" : "ready";
                        if (await overlay.ExecuteScriptAsync("songFrame(" + song + ",'" + mode + "')") != song.ToString())
                            throw new Exception("Stage did not receive song " + song);
                        for (int j=0; j<40 && !stage.Visible; ++j) await Task.Delay(50);
                        for (int j=0; j<60 && ((bool)Field(desktop, "interactive") != learning ||
                             (stage.Region == null) != learning); ++j) await Task.Delay(50);
                        if ((bool)Field(desktop, "interactive") != learning || (stage.Region == null) != learning)
                            throw new Exception("Learn/score interaction mismatch at step " + step);
                        if (!stage.Visible || stage.Parent != video || mpvHost.Parent != video ||
                            stage.Bounds != video.ClientRectangle || mpvHost.Bounds != stage.Bounds ||
                            video.Controls.GetChildIndex(stage) >= video.Controls.GetChildIndex(mpvHost))
                            throw new Exception("Score detached from video at step " + step);
                        string sizeMatches = "Math.abs(innerWidth*devicePixelRatio-" + video.Width +
                            ")<2 && Math.abs(innerHeight*devicePixelRatio-" + video.Height + ")<2";
                        for (int j=0; j<40 && await overlay.ExecuteScriptAsync(sizeMatches) != "true"; ++j)
                            await Task.Delay(50);
                        if (await overlay.ExecuteScriptAsync(sizeMatches) != "true")
                            throw new Exception("Score viewport stale at step " + step);
                    }
                    if (step == 6) {
                        await overlay.ExecuteScriptAsync("songFrame(3,'off'); receive = normalReceive;");
                        for (int j=0; j<40 && stage.Visible; ++j) await Task.Delay(50);
                        if (stage.Visible) throw new Exception("Stale score overlay");
                    }
                    if (step == 2) {
                        // Windows limits the requested size on smaller runner displays.
                        desktop.Size = new Size(960, 680);
                        beforeDetach = desktop.Size;
                    }
                    if (step == 4 && desktop.Size != beforeDetach)
                        throw new Exception("Reattach lost combined window bounds: " + desktop.Size);
                    if (step == 1 || step == 5) desktop.Width = 540;
                    if (step == 3) desktop.Width = 1040;
                    await controller.ExecuteScriptAsync("document.querySelector('#presentation-toggle').click()");
                    ++step;
                }
            } catch (Exception e) { failure = e.ToString(); }
            desktop.Close();
        };
        Application.Run(desktop);
        watchdog.Dispose();
        if (failure != null) { Console.Error.WriteLine(failure); return 1; }
        Console.WriteLine("Offscreen WebView2 desktop and learning stage ready");
        return 0;
    }
}
