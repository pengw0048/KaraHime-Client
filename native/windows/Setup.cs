using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Globalization;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;

sealed partial class Desktop {
    const string PythonUrl = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip";
    const string PythonHash = "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3";
    readonly Label status = new Label { Text="KaraHime", Dock=DockStyle.Fill, TextAlign=ContentAlignment.MiddleCenter,
        ForeColor=Color.White, Padding=new Padding(24) };
    readonly ProgressBar progress = new ProgressBar { Dock=DockStyle.Bottom, Height=8, Style=ProgressBarStyle.Marquee };
    readonly Button english = new Button { Text="English", Width=154, Height=46 };
    readonly Button chinese = new Button { Text="简体中文", Width=154, Height=46 };
    readonly CheckBox mirror = new CheckBox { Width=328, Height=34, ForeColor=Color.White };
    readonly Button retry = new Button { Width=320, Height=44 };
    readonly Button install = new Button { Width=320, Height=44 };
    readonly Button cancel = new Button { Dock=DockStyle.Bottom, Height=42, Visible=false };
    readonly Button logs = new Button { Width=320, Height=38 };
    WebClient downloader;
    Process setup;
    bool zh = CultureInfo.CurrentUICulture.TwoLetterISOLanguageName == "zh";
    bool cancelled;

    // Cancel the installer and its descendants, including uv and Playwright.
    [DllImport("kernel32.dll")] static extern IntPtr CreateJobObject(IntPtr attrs, string name);
    [DllImport("kernel32.dll")] static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    [DllImport("kernel32.dll")] static extern bool TerminateJobObject(IntPtr job, uint code);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
    // Win64 JOBOBJECT_EXTENDED_LIMIT_INFORMATION; all other limits remain zero.
    [StructLayout(LayoutKind.Explicit, Size=144)]
    struct Limits { [FieldOffset(16)] public uint flags; }
    [DllImport("kernel32.dll")] static extern bool SetInformationJobObject(IntPtr job, int kind, ref Limits info, int size);
    IntPtr installJob;

    void CancelSetup() {
        cancelled = true;
        cancel.Enabled = false;
        if (downloader != null) downloader.CancelAsync();
        if (installJob != IntPtr.Zero && TerminateJobObject(installJob, 1)) return;
        if (setup != null) try { if (!setup.HasExited) setup.Kill(); } catch (InvalidOperationException) {}
    }

    public class Preferences {
        public string language { get; set; }
        public bool use_china_mirror { get; set; }
        public bool onboarding_complete { get; set; }
    }

    const string preferencesPath = @"data\app-preferences.json";

    void SaveSetupChoices(Preferences saved) {
        // The very first download is Python itself. Remember the choices before it starts.
        var choices = new Preferences { language=zh ? "zh" : "en", use_china_mirror=mirror.Checked,
                                        onboarding_complete=saved != null && saved.onboarding_complete };
        string temp = preferencesPath + ".tmp";
        File.WriteAllText(temp, new JavaScriptSerializer().Serialize(choices));
        if (File.Exists(preferencesPath)) File.Replace(temp, preferencesPath, null);
        else File.Move(temp, preferencesPath);
    }

    static Preferences ReadPreferences(string folder) {
        string path = Path.Combine(folder, preferencesPath);
        if (File.Exists(path)) {
            try {
                var saved = new JavaScriptSerializer().Deserialize<Preferences>(File.ReadAllText(path));
                if (saved != null && (saved.language == "zh" || saved.language == "en")) {
                    return saved;
                }
            } catch (ArgumentException) {} catch (InvalidOperationException) {}
        }
        return null;
    }

    static void StyleButton(Button button, bool primary = false, bool selected = false) {
        button.FlatStyle = FlatStyle.Flat;
        button.UseVisualStyleBackColor = false;
        button.ForeColor = primary ? Color.FromArgb(30, 15, 56) : Color.White;
        button.BackColor = primary ? Color.FromArgb(197, 165, 255)
            : selected ? Color.FromArgb(77, 48, 124) : Color.FromArgb(43, 37, 64);
        button.FlatAppearance.BorderSize = primary ? 0 : selected ? 2 : 1;
        button.FlatAppearance.BorderColor = selected ? Color.FromArgb(207, 179, 255) : Color.FromArgb(132, 122, 163);
        button.FlatAppearance.MouseOverBackColor = primary ? Color.FromArgb(215, 191, 255) : Color.FromArgb(86, 65, 127);
        button.FlatAppearance.MouseDownBackColor = primary ? Color.FromArgb(174, 137, 242) : Color.FromArgb(66, 49, 97);
        button.Cursor = Cursors.Hand;
    }

    async Task ConfirmSetup(bool update, string error) {
        int width = Px(520);
        int half = (width - Px(12)) / 2;
        var choices = new Panel { Width=width, Font=new Font("Segoe UI", Px(15), GraphicsUnit.Pixel), ForeColor=Color.White };
        var heading = new Label { Width=width, Height=Px(48), TextAlign=ContentAlignment.MiddleCenter,
            Font=new Font("Segoe UI", Px(26), FontStyle.Bold, GraphicsUnit.Pixel) };
        var detail = new Label { Width=width, Top=Px(56), Height=Px(68), TextAlign=ContentAlignment.TopCenter,
            ForeColor=Color.FromArgb(211, 204, 231), AutoEllipsis=true };
        var action = error == null ? install : retry;
        StyleButton(action, true);
        StyleButton(logs);
        chinese.SetBounds(0, Px(124), half, Px(46));
        english.SetBounds(width - half, Px(124), half, Px(46));
        chinese.Visible = english.Visible = !update;
        choices.Controls.AddRange(new Control[] {heading, detail, chinese, english, mirror, action, logs});
        EventHandler center = delegate {
            choices.Location = new Point((ClientSize.Width - choices.Width)/2, (ClientSize.Height - choices.Height)/2);
        };
        ClientSizeChanged += center;
        Action refresh = delegate {
            string welcome = zh ? "欢迎使用 KaraHime" : "Welcome to KaraHime";
            string title = zh ? "需要更新组件" : "Component Update";
            string first = zh ? "首次使用需要下载并安装组件。\r\n完成后将自动打开点歌界面。" :
                "Install the required components to get started.\r\nThe song browser will open automatically.";
            string upgrade = zh ? "这个版本需要补充安装一些组件。\r\n完成后将自动打开点歌界面。" :
                "This version needs a few more components.\r\nThe song browser will open when ready.";
            heading.Text = update ? title : welcome;
            detail.Text = error ?? (update ? upgrade : first);
            chinese.Text = zh ? "✓  简体中文" : "简体中文";
            english.Text = zh ? "English" : "✓  English";
            StyleButton(chinese, false, zh);
            StyleButton(english, false, !zh);
            mirror.Visible = update || zh || mirror.Checked;
            mirror.Text = zh ? "使用中国大陆安装源" : "Use mainland China installation mirrors";
            install.Text = zh ? "安装并打开" : "Install and Open";
            retry.Text = zh ? "重试" : "Retry";
            logs.Text = zh ? "查看日志" : "View Logs";
            logs.Visible = error != null;
            mirror.SetBounds(0, Px(update ? 116 : 184), width, Px(34));
            action.SetBounds(0, mirror.Visible ? mirror.Bottom + Px(18) : english.Bottom + Px(24), width, Px(48));
            logs.SetBounds(0, action.Bottom + Px(12), width, Px(42));
            choices.Height = logs.Visible ? logs.Bottom : action.Bottom;
            center(null, EventArgs.Empty);
            cancel.Text = zh ? "取消安装" : "Cancel Installation";
        };
        var result = new TaskCompletionSource<bool>();
        EventHandler en = delegate { zh = false; refresh(); };
        EventHandler cn = delegate { zh = true; refresh(); };
        EventHandler start = delegate { result.TrySetResult(true); };
        english.Click += en;
        chinese.Click += cn;
        action.Click += start;
        status.Hide();
        Controls.Add(choices);
        refresh();
        await result.Task;
        action.Click -= start;
        english.Click -= en;
        chinese.Click -= cn;
        ClientSizeChanged -= center;
        heading.Dispose();
        detail.Dispose();
        choices.Controls.Clear();
        status.Show();
        choices.Dispose();
    }

    static readonly string[] EnglishStages = {"Preparing runtime", "Installing components", "Downloading search components", "Downloading player", "Removing resources of earlier versions", "Finishing installation checks"};
    static readonly string[] ChineseStages = {"准备运行环境", "安装应用组件", "下载搜索组件", "下载播放器", "清理旧版资源", "完成安装检查"};
    int step, part = 1, parts = 1;
    string component = "";
    bool retrying;
    public class Download {
        public long downloaded_bytes { get; set; }
        public long total_bytes { get; set; }
        public bool finished { get; set; }
    }

    static string Bytes(long value) {
        return value >= 1000000 ? (value / 1000000.0).ToString("0.##") + " MB"
            : value >= 1000 ? (value / 1000.0).ToString("0.#") + " KB" : value + " B";
    }

    void RenderProgress(Download item, double? fraction) {
        if (closing || step == 0) return;
        var labels = zh ? ChineseStages : EnglishStages;
        string stageNumber = zh ? "第 " + step + "/" + labels.Length + " 步" : "Step " + step + " of " + labels.Length;
        string detail = "";
        if (item != null) {
            if (item.total_bytes > 0) {
                detail = Bytes(item.downloaded_bytes) + " / " + Bytes(item.total_bytes);
                fraction = Math.Min(1, (double)item.downloaded_bytes / item.total_bytes);
            } else {
                detail = (zh ? "已下载 " + Bytes(item.downloaded_bytes) : Bytes(item.downloaded_bytes) + " downloaded");
            }
        }
        if (fraction.HasValue) detail += (detail.Length == 0 ? "" : " · ") + (int)(fraction.Value * 100) + "%";
        if (fraction == 1 && (item == null || item.finished)) detail += zh ? " · 正在安装" : " · Installing";
        string caption = component.Length == 0 ? "" : part + "/" + parts + " · " + component;
        if (retrying) caption += zh ? " · 重试中" : " · Retrying";
        status.Text = "KaraHime\r\n\r\n" + stageNumber + " · " + labels[step-1] + "…\r\n"
            + caption + "\r\n" + (detail.Length == 0 ? "…" : detail);
        // Bytes and percent describe the current file. The bar spans the whole installation.
        double within = (part - 1 + (fraction ?? 0)) / parts;
        int overall = (int)(100 * (step - 1 + within) / labels.Length);
        progress.Value = Math.Max(progress.Value, overall);
        progress.Visible = true;
    }

    // Consume the same setup log records as InstallationProgress in the Mac launcher.
    void ShowProgress(string line) {
        if (line.StartsWith("[SetupStage] ")) {
            var match = Regex.Match(line, @"^\[SetupStage\] ([1-6])/6$");
            if (!match.Success) return;
            step = int.Parse(match.Groups[1].Value);
            part = parts = 1;
            retrying = false;
            component = step == 3 ? "Chromium" : "";
            RenderProgress(null, null);
        } else if (line.StartsWith("[SetupPart] ")) {
            var match = Regex.Match(line, @"^\[SetupPart\] (\d{1,3})/(\d{1,3}) (.+)$");
            if (!match.Success) return;
            int index = int.Parse(match.Groups[1].Value), count = int.Parse(match.Groups[2].Value);
            if (index < 1 || index > count) return;
            part = index;
            parts = count;
            component = match.Groups[3].Value;
            if (component == "packages") component = zh ? "应用依赖" : "Python packages";
            if (component == "LICENSE") component = zh ? "字体许可" : "Font license";
            retrying = false;
            RenderProgress(null, null);
        } else if (line.StartsWith("[Setup] Retrying ")) {
            retrying = true;
            RenderProgress(null, null);
        } else if (step > 0 && line.StartsWith("[Download] ")) {
            try {
                var item = new JavaScriptSerializer().Deserialize<Download>(line.Substring(11));
                if (item != null && item.downloaded_bytes >= 0 && item.total_bytes >= 0)
                    RenderProgress(item, null);
            } catch (ArgumentException) {} catch (InvalidOperationException) {}
        } else if ((step == 1 || step == 3) && (line.Contains("|") || line.Contains("#"))) {
            var match = Regex.Match(line, @"([0-9]+(?:\.[0-9]+)?)%");
            double value;
            if (match.Success && double.TryParse(match.Groups[1].Value, NumberStyles.AllowDecimalPoint,
                    CultureInfo.InvariantCulture, out value) && value <= 100)
                RenderProgress(null, value / 100);
        }
    }

    const string folder = @"runtime\python";
    const string archive = @"runtime\python.zip";
    const string next = @"runtime\python.new";

    bool HasPython() {
        return File.Exists(folder + @"\python.exe") && File.Exists(folder + @"\python312.dll") &&
            File.Exists(folder + @"\python312.zip") && File.Exists(folder + @"\python312._pth") &&
            File.Exists(folder + @"\version") && File.ReadAllText(folder + @"\version") == PythonHash;
    }

    async Task DownloadPython(string url) {
        ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
        using (downloader = new WebClient()) {
            downloader.DownloadProgressChanged += delegate(object o, DownloadProgressChangedEventArgs e) {
                RenderProgress(new Download { downloaded_bytes=e.BytesReceived,
                    total_bytes=Math.Max(0, e.TotalBytesToReceive), finished=e.ProgressPercentage == 100 }, null);
            };
            downloader.Headers[HttpRequestHeader.UserAgent] = "KaraHime/1.0 (+https://karahime.space)";
            try { await downloader.DownloadFileTaskAsync(new Uri(url), archive); }
            finally { downloader = null; }
        }
        using (var file = File.OpenRead(archive))
        using (var hash = SHA256.Create()) {
            if (BitConverter.ToString(hash.ComputeHash(file)).Replace("-", "").ToLowerInvariant() != PythonHash)
                throw new InvalidDataException("Python checksum mismatch.");
        }
    }

    async Task Python() {
        ShowProgress("[SetupStage] 1/6");
        ShowProgress("[SetupPart] 1/3 Python");
        bool downloaded = false;
        if (mirror.Checked) {
            try {
                await DownloadPython("https://downloads.karahime.space/dependencies/python/python-3.12.10-embed-amd64.zip");
                downloaded = true;
            } catch (WebException) { retrying = true; } catch (InvalidDataException) { retrying = true; }
        }
        if (cancelled) return;
        if (!downloaded) await DownloadPython(PythonUrl);
        if (cancelled) return;
        if (Directory.Exists(next)) Directory.Delete(next, true);
        ZipFile.ExtractToDirectory(archive, next);
        File.WriteAllText(next + @"\python312._pth", "python312.zip\n.\n..\\..\nLib\\site-packages\nimport site\n");
        File.WriteAllText(next + @"\version", PythonHash);
        if (Directory.Exists(folder)) Directory.Delete(folder, true);
        Directory.Move(next, folder);
        File.Delete(archive);
    }

    async Task<int> Install(string args) {
        var info = new ProcessStartInfo(@"runtime\python\python.exe", "-X utf8 -u runtime_setup.py" + args);
        info.CreateNoWindow = true;
        info.UseShellExecute = false;
        info.RedirectStandardError = true;
        info.StandardErrorEncoding = Encoding.UTF8;
        info.WorkingDirectory = root;
        bool check = args == " --check";
        info.RedirectStandardInput = !check;
        if (!check) info.Arguments += " --wait-for-job";
        using (var log = check ? null : File.CreateText(@"data\controller\setup.log"))
        using (var child = new Process {StartInfo=info}) {
            child.Start();
            setup = child;
            try {
                if (check) {
                    string errors = await child.StandardError.ReadToEndAsync();
                    await Task.Run(delegate { child.WaitForExit(); });
                    if (child.ExitCode == 0 || child.ExitCode == 10 || child.ExitCode == 11) return child.ExitCode;
                    throw new Exception(errors);
                }
                installJob = CreateJobObject(IntPtr.Zero, null);
                var limits = new Limits { flags=0x2000 }; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                if (installJob == IntPtr.Zero || !SetInformationJobObject(installJob, 9, ref limits, Marshal.SizeOf(limits))
                        || !AssignProcessToJobObject(installJob, child.Handle))
                    throw new Exception("Cannot supervise the component installer.");
                // Pass a single byte, independent of the Windows console code page or BOM.
                child.StandardInput.BaseStream.WriteByte(1);
                child.StandardInput.Close();
                log.AutoFlush = true;
                string line;
                while ((line = await child.StandardError.ReadLineAsync()) != null) {
                    ShowProgress(line.Trim());
                    await log.WriteLineAsync(line);
                }
                await Task.Run(delegate { child.WaitForExit(); });
                if (child.ExitCode != 0) throw new Exception(zh ? "组件安装失败" : "Component installation failed");
                return 0;
            } finally {
                if (installJob != IntPtr.Zero) CloseHandle(installJob);
                installJob = IntPtr.Zero;
                setup = null;
                if (!child.HasExited) {
                    try { child.Kill(); } catch (InvalidOperationException) {}
                    child.WaitForExit();
                }
            }
        }
    }

    async Task PrepareRuntime() {
        var saved = ReadPreferences(root);
        if (saved != null) {
            zh = saved.language == "zh";
            mirror.Checked = saved.use_china_mirror;
        }
        bool update = saved != null && saved.onboarding_complete;
        progress.Visible = false;
        Controls.Add(progress);
        status.Font = new Font("Segoe UI", Px(19), GraphicsUnit.Pixel);
        progress.Height = Px(8);
        cancel.Height = Px(42);
        StyleButton(cancel);
        cancel.Font = new Font("Segoe UI", Px(15), GraphicsUnit.Pixel);
        Controls.Add(cancel);
        cancel.Click += delegate { CancelSetup(); };
        logs.Click += delegate {
            Process.Start(new ProcessStartInfo(Path.Combine(root, @"data\controller")) { UseShellExecute=true });
        };
        string error = null;
        try {
            if (saved != null && HasPython()) {
                status.Text = zh ? "正在检查组件…" : "Checking components…";
                int check = await Install(" --check");
                if (check == 0) return;
                update = check == 10;
            }
        } catch (Exception ex) {
            if (closing) return;
            File.AppendAllText(@"data\controller\setup.log", ex + Environment.NewLine);
            error = zh ? "无法检查运行环境，请重新安装组件。" : "Could not check the runtime. Reinstall components.";
        }
        MinimumSize = MinimumWindow(600);
        bool repairPython = error != null;
        while (!closing) {
            await ConfirmSetup(update, error);
            if (closing) return;
            error = null;
            step = progress.Value = 0;
            progress.Style = ProgressBarStyle.Continuous;
            cancelled = false;
            cancel.Enabled = cancel.Visible = true;
            try {
                status.Text = zh ? "正在检查组件…" : "Checking components…";
                SaveSetupChoices(saved);
                if (repairPython || !HasPython()) await Python();
                if (cancelled) continue;
                repairPython = false;
                await Install("");
                if (cancelled) continue;
                progress.Value = 100;
                MinimumSize = MinimumWindow(460);
                status.Text = zh ? "正在启动…" : "Starting…";
                return;
            } catch (Exception ex) {
                if (closing) return;
                if (!cancelled) {
                    try { File.AppendAllText(@"data\controller\setup.log", ex + Environment.NewLine); } catch (IOException) {}
                    error = ex.Message;
                }
            } finally {
                progress.Hide();
                cancel.Hide();
            }
        }
    }
}
