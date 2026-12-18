using System;
using System.IO;
using System.Linq;
using System.Drawing;
using System.Globalization;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

sealed partial class Desktop {
    const string Downloads = "https://downloads.karahime.space/";
    const string Feed = "https://karahime.space/site-assets/windows.txt";
    string resetLevel;
    bool busyMaintenance, signingOut;
    FileStream installer;
    readonly System.Windows.Forms.Timer updateTimer = new System.Windows.Forms.Timer { Interval=86400000 };

    static readonly Version Installed = new Version(File.ReadAllText(
        Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "windows-version.txt")).Trim());

    internal static Version ReadFeed(string feed, out string hash) {
        var match = Regex.Match(feed, @"\AKaraHime-Windows-x64 ([0-9]+\.[0-9]+\.[0-9]+) ([a-f0-9]{64})\n?\z");
        if (!match.Success) throw new InvalidDataException();
        hash = match.Groups[2].Value;
        return new Version(match.Groups[1].Value);
    }

    static void Fetch(string file, Stream output, int limit, int timeout = 15000) {
        ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
        var request = (HttpWebRequest)WebRequest.Create(file);
        request.AllowAutoRedirect = false;
        request.Timeout = request.ReadWriteTimeout = timeout;
        using (var response = (HttpWebResponse)request.GetResponse())
        using (var input = response.GetResponseStream()) {
            if (response.StatusCode != HttpStatusCode.OK || response.ContentLength > limit)
                throw new InvalidDataException();
            byte[] buffer = new byte[65536];
            int count;
            while ((count = input.Read(buffer, 0, buffer.Length)) > 0) {
                if ((limit -= count) < 0) throw new InvalidDataException();
                output.Write(buffer, 0, count);
            }
        }
    }

    internal static FileStream VerifiedInstaller(string path, string hash) {
        var file = File.Open(path, FileMode.Open, FileAccess.Read, FileShare.Read);
        try {
            using (var sha = SHA256.Create())
                if (BitConverter.ToString(sha.ComputeHash(file)).Replace("-", "").ToLowerInvariant() != hash)
                    throw new InvalidDataException();
            return file;
        } catch { file.Dispose(); throw; }
    }

    internal enum UpdateCheck { Startup, Background, Manual }

    static string FetchNotes(Version latest, bool chinese) {
        string url = "https://karahime.space/site-assets/updates/" + Installed + (chinese ? "/zh.txt" : "/en.txt");
        try {
            using (var data = new MemoryStream()) {
                Fetch(url, data, 256 * 1024, 3000);
                var text = Encoding.UTF8.GetString(data.ToArray());
                // A site deployment may have changed the latest release since the installer check.
                if (text.StartsWith("KaraHime " + latest + "\n", StringComparison.Ordinal))
                    return text.TrimEnd().Replace("\n", Environment.NewLine);
            }
        } catch (WebException ex) {
            if (ex.Response != null) ex.Response.Dispose();
        } catch (IOException) {
        } catch (InvalidDataException) {
        }
        return null;
    }

    internal static Form UpdateDialog(UpdateCheck check, Version latest, bool chinese, string notes = null) {
        if (check == UpdateCheck.Background || latest <= Installed) return null;
        var dialog = new Form {
            Text = chinese ? "KaraHime 软件更新" : "KaraHime Software Update",
            Font = SystemFonts.MessageBoxFont, AutoScaleMode = AutoScaleMode.Font,
            FormBorderStyle = FormBorderStyle.FixedDialog, StartPosition = FormStartPosition.CenterParent,
            ShowInTaskbar = false, MinimizeBox = false, MaximizeBox = false,
            AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink
        };
        var panel = new TableLayoutPanel { AutoSize = true, ColumnCount = 1, Padding = new Padding(18) };
        panel.Controls.Add(new Label { AutoSize = true, Font = SystemFonts.CaptionFont,
            Text = chinese ? "发现新版本 KaraHime " + latest : "KaraHime " + latest + " is available" });
        panel.Controls.Add(new Label { AutoSize = true, Margin = new Padding(3, 10, 3, 16),
            Text = chinese ? "当前版本为 " + Installed + "。下载完成后会再次询问是否安装并重启。"
                           : "You have version " + Installed + ". We’ll ask before installing and restarting." });
        if (!String.IsNullOrEmpty(notes))
            panel.Controls.Add(new TextBox {
                Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical,
                Width = 470, Height = 190, Text = notes, Margin = new Padding(3, 0, 3, 12)
            });
        var buttons = new FlowLayoutPanel { AutoSize = true, Anchor = AnchorStyles.Right, WrapContents = false };
        var later = new Button { AutoSize = true, Text = chinese ? "稍后再说" : "Later", DialogResult = DialogResult.Cancel };
        var download = new Button { AutoSize = true, Text = chinese ? "下载更新" : "Download Update", DialogResult = DialogResult.OK };
        buttons.Controls.Add(later);
        buttons.Controls.Add(download);
        panel.Controls.Add(buttons);
        dialog.Controls.Add(panel);
        dialog.CancelButton = later;
        dialog.AcceptButton = download;
        return dialog;
    }

    async void CheckUpdate(UpdateCheck check) {
        if (busyMaintenance || closing) return;
        busyMaintenance = true;
        bool interactiveCheck = check == UpdateCheck.Manual;
        try {
            controllerCore.PostWebMessageAsString("checking");
            string digest = null;
            var latest = await Task.Run(delegate {
                using (var feed = new MemoryStream()) {
                    Fetch(Feed, feed, 2048);
                    return ReadFeed(Encoding.ASCII.GetString(feed.ToArray()), out digest);
                }
            });
            if (closing) return;
            if (latest <= Installed) {
                if (interactiveCheck) Notice("已是最新版本。", "KaraHime is up to date.");
                return;
            }
            controllerCore.PostWebMessageAsString("available");
            if (check == UpdateCheck.Background) return;
            var notes = await Task.Run(() => FetchNotes(latest, zh));
            if (closing) return;
            using (var dialog = UpdateDialog(check, latest, zh, notes)) {
                if (dialog == null || dialog.ShowDialog(this) != DialogResult.OK || closing) return;
            }
            interactiveCheck = true;
            controllerCore.PostWebMessageAsString("downloading");
            string name = "KaraHime-" + latest.ToString() + "-Windows-x64-Setup.exe";
            var verified = await Task.Run(delegate {
                string folder = Directory.CreateDirectory(Path.Combine(root, @"data\updates")).FullName;
                string path = Path.Combine(folder, name);
                if (File.Exists(path)) {
                    try { return VerifiedInstaller(path, digest); }
                    catch (InvalidDataException) { File.Delete(path); }
                }
                try {
                    using (var output = File.Open(path, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                        Fetch(Downloads + name, output, 25 * 1024 * 1024);
                    return VerifiedInstaller(path, digest);
                } catch { File.Delete(path); throw; }
            });
            if (closing || !Confirm("更新已就绪。现在停止播放和录音，安装并重新打开？",
                                    "Update ready. Stop playback and recording, install and reopen now?")) {
                verified.Dispose();
                return;
            }
            installer = verified;
            Close();
        } catch (Exception ex) {
            var error = ex as WebException;
            var response = error == null ? null : error.Response as HttpWebResponse;
            if (interactiveCheck && !closing) {
                if (response != null && response.StatusCode == HttpStatusCode.NotFound)
                    Notice("暂未发布可下载的更新。", "No downloadable update has been published yet.");
                else Notice("无法下载或验证更新，请稍后重试。", "Could not download or verify the update. Try again later.");
            }
            if (response != null) response.Dispose();
        } finally {
            busyMaintenance = false;
            if (!closing && controllerCore != null) controllerCore.PostWebMessageAsString("idle");
        }
    }

    void Notice(string chinese, string english) {
        MessageBox.Show(IsDisposed ? null : this, zh ? chinese : english, "KaraHime", MessageBoxButtons.OK, MessageBoxIcon.Information);
    }

    bool Confirm(string chinese, string english) {
        return MessageBox.Show(this, zh ? chinese : english, Text, MessageBoxButtons.YesNo,
                               MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) == DialogResult.Yes;
    }

    async void Reset(string level) {
        if (busyMaintenance || closing) return;
        busyMaintenance = true;
        try {
            ValidatePaths(root);
            if (level == "downloads") {
                if (!Confirm("清除运行环境、工具和歌曲缓存并退出？保留录音、点歌历史、设置和登录。下次启动需重新下载。",
                             "Clear downloaded components and song cache, then quit? Keeps recordings, history, settings and sign-in. Components will download again next launch.")) return;
            } else {
                if (!Confirm("永久删除这台电脑上的录音、历史、设置、日志和下载内容并退出？此操作无法撤销。" +
                             (level == "all" ? "保留登录。" : "同时退出登录，不会取消订阅。"),
                             "Permanently delete recordings, history, settings, logs and downloads on this PC and quit? This cannot be undone. " +
                             (level == "all" ? "Keeps sign-in." : "Also signs out without canceling your subscription."))) return;
            }
            if (level == "signout") {
                signingOut = true;
                await Task.Run(delegate {
                    var request = (HttpWebRequest)WebRequest.Create(origin + "api/subscription/logout");
                    request.Proxy = null;
                    request.AllowAutoRedirect = false;
                    request.Timeout = request.ReadWriteTimeout = 30000;
                    request.Method = "POST";
                    request.ContentType = "application/json";
                    request.ContentLength = 2;
                    using (var stream = request.GetRequestStream()) stream.Write(Encoding.ASCII.GetBytes("{}"), 0, 2);
                    using (var response = (HttpWebResponse)request.GetResponse())
                        if (response.StatusCode != HttpStatusCode.OK) throw new IOException();
                });
                signingOut = false;
            }
            resetLevel = level;
            Close();
        } catch (Exception) {
            Notice("无法完成重置，没有清除本地数据。", "Reset failed. No local data was cleared.");
        } finally { signingOut = busyMaintenance = false; }
    }

    static void ValidatePaths(string folder) {
        foreach (string name in new[] {".", "runtime", @"runtime\bin", "data", @"data\controller"}) {
            try {
                if ((File.GetAttributes(Path.Combine(folder, name)) & FileAttributes.ReparsePoint) != 0)
                    throw new InvalidDataException();
            } catch (FileNotFoundException) {} catch (DirectoryNotFoundException) {}
        }
    }

    // Never descend into junctions. Keep the microphone helper shipped with the installer.
    static void RemoveEntry(string path) {
        var attr = File.GetAttributes(path);
        if ((attr & FileAttributes.Directory) == 0) {
            if ((attr & (FileAttributes.ReparsePoint | FileAttributes.ReadOnly)) == FileAttributes.ReadOnly)
                File.SetAttributes(path, attr & ~FileAttributes.ReadOnly);
            File.Delete(path);
            return;
        }
        if ((attr & FileAttributes.ReparsePoint) == 0)
            foreach (string child in Directory.GetFileSystemEntries(path)) RemoveEntry(child);
        Directory.Delete(path);
    }

    internal static Form UninstallDialog(bool chinese, out CheckBox erase) {
        var dialog = new Form {
            Text = chinese ? "卸载 KaraHime" : "Uninstall KaraHime",
            Font = SystemFonts.MessageBoxFont, AutoScaleMode = AutoScaleMode.Font,
            FormBorderStyle = FormBorderStyle.FixedDialog, StartPosition = FormStartPosition.CenterScreen,
            MinimizeBox = false, MaximizeBox = false, AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink
        };
        var panel = new TableLayoutPanel { AutoSize = true, ColumnCount = 1, Padding = new Padding(18) };
        panel.Controls.Add(new Label { AutoSize = true, Text = chinese ?
            "将删除程序、下载的组件、歌曲缓存和日志，并退出本机登录。\n卸载不会取消订阅。" :
            "This removes the app, downloaded components, song cache and logs.\nYou will be signed out on this PC. Your subscription will continue." });
        erase = new CheckBox { AutoSize = true, Margin = new Padding(3, 18, 3, 18), Text = chinese ?
            "同时永久删除录音、歌单、点歌历史和个人设置（无法撤销）" :
            "Also permanently delete recordings, playlists, history and settings" };
        panel.Controls.Add(erase);
        var buttons = new FlowLayoutPanel { AutoSize = true, Anchor = AnchorStyles.Right, WrapContents = false };
        var cancel = new Button { AutoSize = true, Text = chinese ? "取消" : "Cancel", DialogResult = DialogResult.Cancel };
        var remove = new Button { AutoSize = true, Text = chinese ? "卸载" : "Uninstall", DialogResult = DialogResult.OK };
        buttons.Controls.Add(cancel);
        buttons.Controls.Add(remove);
        panel.Controls.Add(buttons);
        dialog.Controls.Add(panel);
        dialog.CancelButton = cancel;
        dialog.AcceptButton = cancel;
        return dialog;
    }

    static int Uninstall(bool silent) {
        string folder = AppDomain.CurrentDomain.BaseDirectory;
        bool erase = false;
        try {
            ValidatePaths(folder);
            if (!silent) {
                Application.EnableVisualStyles();
                var saved = ReadPreferences(folder);
                bool chinese = saved == null ? CultureInfo.CurrentUICulture.TwoLetterISOLanguageName == "zh"
                                             : saved.language == "zh";
                CheckBox choice;
                using (var dialog = UninstallDialog(chinese, out choice)) {
                    if (dialog.ShowDialog() != DialogResult.OK) return 2;
                    erase = choice.Checked;
                }
            }
            RemoveWithRetry(folder, erase ? "all" : "uninstall");
            return 0;
        } catch (Exception) { return 1; }
    }

    internal static void RemoveLocal(string folder, string level) {
        if (level != "all" && level != "signout" && level != "downloads" && level != "uninstall") throw new ArgumentException();
        ValidatePaths(folder);
        string runtime = Path.Combine(folder, "runtime");
        foreach (string path in Directory.Exists(runtime) ? Directory.GetFileSystemEntries(runtime) : new string[0]) {
            if (Path.GetFileName(path) != "bin") { RemoveEntry(path); continue; }
            foreach (string file in Directory.GetFileSystemEntries(path))
                if (Path.GetFileName(file) != "microphone.exe" && Path.GetFileName(file) != "LICENSE.MIT")
                    RemoveEntry(file);
        }
        var targets = level == "downloads" || level == "uninstall" ? new[] {"tools","browser","browsers","models","media","assets","player",
            "updates",@"controller\subtitles",@"controller\comparison-audio"} : new[] {""};
        if (level == "uninstall")
            targets = targets.Concat(new[] {
                "probes", "webview", "browser.lock", @"controller\logs", @"controller\startup.log",
                @"controller\windows.log", @"controller\setup.log", @"controller\setup.lock",
                @"controller\subscription-entitlement.json" }).ToArray();
        foreach (string target in targets) {
            string path = Path.Combine(folder, "data", target);
            if (Directory.Exists(path) || File.Exists(path)) RemoveEntry(path);
        }
    }

    static void RemoveWithRetry(string folder, string level) {
        // WebView2 can release profile files after the form closes.
        for (int n = 0; ; n++) {
            try { RemoveLocal(folder, level); return; }
            catch (Exception ex) {
                if (n >= 60 || !(ex is IOException || ex is UnauthorizedAccessException)) throw;
                Thread.Sleep(250);
            }
        }
    }

    void FinishReset() {
        if (resetLevel == null) return;
        try { RemoveWithRetry(root, resetLevel); }
        catch (Exception ex) {
            Notice("部分文件无法清除，请重新打开后重试。\n" + ex.Message,
                   "Some files could not be cleared. Reopen and retry.\n" + ex.Message);
        }
    }
}
