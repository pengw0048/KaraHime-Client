import AppKit
import WebKit
import Foundation
import Darwin
#if KARAHIME_SPARKLE
import Sparkle
#endif

enum NativeLanguage {
    private struct Preferences: Codable {
        let language: String
        let onboarding_complete: Bool?
        let use_china_mirror: Bool?
    }

    static var code = system()

    private static func preferences(project: URL) -> Preferences? {
        let path = project.appendingPathComponent("data/app-preferences.json")
        guard let data = try? Data(contentsOf: path), data.count <= 16_384 else { return nil }
        return try? JSONDecoder().decode(Preferences.self, from: data)
    }

    static func read(project: URL) -> String {
        guard let language = preferences(project: project)?.language,
              ["zh", "en"].contains(language) else { return system() }
        return language
    }

    static func usesChinaMirror(project: URL) -> Bool {
        preferences(project: project)?.use_china_mirror == true
    }

    static func save(_ language: String, project: URL, useChinaMirror: Bool) throws {
        let previous = preferences(project: project)
        if previous?.language == language && previous?.onboarding_complete != nil
            && (previous?.use_china_mirror == true) == useChinaMirror { return }
        let value = Preferences(language: language, onboarding_complete: previous?.onboarding_complete ?? false,
                                use_china_mirror: useChinaMirror ? true : nil)
        let directory = project.appendingPathComponent("data", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let data = try JSONEncoder().encode(value)
        try data.write(to: directory.appendingPathComponent("app-preferences.json"), options: .atomic)
    }

    /// Before the user chooses, follow the Mac's language. The global list, not this app's own
    /// AppleLanguages override, which `configure` writes.
    static func system() -> String {
        let global = CFPreferencesCopyAppValue("AppleLanguages" as CFString, kCFPreferencesAnyApplication) as? [String]
        guard let first = global?.first else { return "en" }
        return first.lowercased().hasPrefix("zh") ? "zh" : "en"
    }

    static func configure(project: URL) {
        code = read(project: project)
        // Framework resource languages are selected once per process, before Sparkle starts.
        UserDefaults.standard.set([code == "en" ? "en" : "zh-Hans"], forKey: "AppleLanguages")
    }
}

func localized(_ chinese: String, _ english: String) -> String {
    NativeLanguage.code == "en" ? english : chinese
}

#if KARAHIME_SPARKLE
/// Sparkle reads its strings in the current interface language, also after a change while running.
final class SparkleLanguageBundle: Bundle, @unchecked Sendable {
    override func localizedString(forKey key: String, value: String?, table tableName: String?) -> String {
        guard let path = path(forResource: NativeLanguage.code == "en" ? "Base" : "zh_CN", ofType: "lproj"),
              let strings = Bundle(path: path) else { return super.localizedString(forKey: key, value: value, table: tableName) }
        return strings.localizedString(forKey: key, value: value, table: tableName)
    }
}
#endif

private let bundledProjectManifest = ".karahime-bundle.json"
private let supportEmailAddress = "support@karahime.space"
private let appVersionPolicySession: URLSession = {
    let configuration = URLSessionConfiguration.ephemeral
    configuration.timeoutIntervalForRequest = 3
    configuration.timeoutIntervalForResource = 3
    return URLSession(configuration: configuration)
}()

struct AppReleaseVersion: Comparable {
    let parts: [Int]

    init?(_ value: String) {
        let fields = value.split(separator: ".", omittingEmptySubsequences: false)
        guard fields.count == 3, fields.allSatisfy({ !$0.isEmpty && $0.utf8.allSatisfy { (48...57).contains($0) } }) else {
            return nil
        }
        let numbers = fields.compactMap { Int($0) }
        guard numbers.count == 3 else { return nil }
        parts = numbers
    }

    static func < (lhs: Self, rhs: Self) -> Bool { lhs.parts.lexicographicallyPrecedes(rhs.parts) }
}

struct AppVersionPolicy: Decodable {
    let latest_version: String
    let minimum_supported_version: String

    enum Decision { case current, recommended, required }

    func decision(for currentVersion: String) -> Decision? {
        guard let current = AppReleaseVersion(currentVersion), let latest = AppReleaseVersion(latest_version),
              let minimum = AppReleaseVersion(minimum_supported_version), minimum <= latest else { return nil }
        if current < minimum { return .required }
        return current < latest ? .recommended : .current
    }
}

@discardableResult
func fetchAppVersionPolicy(from url: URL, session: URLSession = appVersionPolicySession,
                           completion: @escaping (AppVersionPolicy?) -> Void) -> URLSessionDataTask {
    var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData, timeoutInterval: 3)
    request.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
    let task = session.dataTask(with: request) { data, response, error in
        let policy: AppVersionPolicy?
        if error == nil, let response = response as? HTTPURLResponse, response.statusCode == 200,
           let data, data.count <= 16_384 {
            policy = try? JSONDecoder().decode(AppVersionPolicy.self, from: data)
        } else {
            policy = nil
        }
        DispatchQueue.main.async { completion(policy) }
    }
    task.resume()
    return task
}

private func supportEmailURL(reportIssue: Bool) -> URL {
    var components = URLComponents(string: "mailto:\(supportEmailAddress)")!
    if reportIssue {
        let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? localized("未知", "Unknown")
        let body = """
        \(localized("问题描述：", "Issue:"))

        \(localized("复现步骤：", "Steps to reproduce:"))
        1.

        \(localized("预期结果：", "Expected result:"))

        \(localized("实际结果：", "Actual result:"))

        KaraHime: \(version)
        macOS: \(ProcessInfo.processInfo.operatingSystemVersionString)
        """
        components.queryItems = [URLQueryItem(name: "subject", value: localized("KaraHime 问题反馈", "KaraHime issue report")),
                                 URLQueryItem(name: "body", value: body)]
    }
    return components.url!
}

struct BundledProjectError: LocalizedError {
    let detail: String
    var errorDescription: String? { localized("无法准备应用文件：\(detail) 请重新下载 KaraHime.app 后重试。", "Unable to prepare application files: \(detail) Download KaraHime.app again and retry.") }
}

private func managedProjectFiles(_ directory: URL) throws -> [String] {
    let manifest = directory.appendingPathComponent(bundledProjectManifest)
    let attributes = try FileManager.default.attributesOfItem(atPath: manifest.path)
    guard attributes[.type] as? FileAttributeType == .typeRegular,
          let value = try JSONSerialization.jsonObject(with: Data(contentsOf: manifest)) as? [String: Any],
          let files = value["files"] as? [String], Set(files).count == files.count else {
        throw BundledProjectError(detail: localized("应用文件清单无效。", "The application file manifest is invalid."))
    }
    let protected = Set(["data", ".venv", ".git", ".cache", ".wrangler", "node_modules", "dist",
                         "tmp", "temp", "keys", ".ssh", "__pycache__", ".pytest_cache",
                         bundledProjectManifest, ".karahime-bundle.lock"])
    for file in files {
        let parts = file.split(separator: "/", omittingEmptySubsequences: false).map(String.init)
        guard !file.hasPrefix("/"), !file.contains("\\"),
              !file.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }),
              parts.allSatisfy({ !$0.isEmpty && $0 != "." && $0 != ".."
                  && !protected.contains($0.lowercased()) && !$0.lowercased().hasPrefix(".env") }) else {
            throw BundledProjectError(detail: localized("应用文件清单包含不安全的路径。", "The application file manifest contains an unsafe path."))
        }
    }
    return files.sorted()
}

private func managedProjectPath(_ name: String, in directory: URL, required: Bool = false) throws -> URL {
    var path = directory
    let parts = name.split(separator: "/").map(String.init)
    for (index, part) in parts.enumerated() {
        path.appendPathComponent(part)
        do {
            let attributes = try FileManager.default.attributesOfItem(atPath: path.path)
            let expected: FileAttributeType = index == parts.count - 1 ? .typeRegular : .typeDirectory
            guard attributes[.type] as? FileAttributeType == expected else {
                throw BundledProjectError(detail: localized("应用文件路径被链接或其它文件占用：\(name)。", "An application file path is occupied by a link or another file: \(name)."))
            }
        } catch let error as NSError where error.domain == NSCocoaErrorDomain
            && [NSFileNoSuchFileError, NSFileReadNoSuchFileError].contains(error.code) {
            if required { throw BundledProjectError(detail: localized("应用包缺少文件：\(name)。", "The application bundle is missing a file: \(name).")) }
        }
    }
    return path
}

func defaultSupportRoot() -> URL {
    FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Application Support/KaraHime", isDirectory: true)
}

/// Resolve a development checkout or synchronize a sealed app's managed sources.
/// supportRoot is injectable so filesystem checks never need the user's installation.
func launcherProject(bundleURL: URL, suppliedProject: URL? = nil, supportRoot: URL? = nil) throws -> URL {
    if let suppliedProject { return suppliedProject.standardizedFileURL }
    let manager = FileManager.default
    let payload = bundleURL.appendingPathComponent("Contents/Resources/project", isDirectory: true)
    guard manager.fileExists(atPath: payload.path) else { return bundleURL.deletingLastPathComponent() }
    do {
        let source = payload.resolvingSymlinksInPath().standardizedFileURL
        let files = try managedProjectFiles(source)
        guard Set(["edition.json", "pyproject.toml", "scripts/manage.sh"]).isSubset(of: Set(files)) else {
            throw BundledProjectError(detail: localized("应用包缺少启动文件。", "The application bundle is missing its launcher files."))
        }
        let editionPath = try managedProjectPath("edition.json", in: source, required: true)
        let configuration = try JSONSerialization.jsonObject(with: Data(contentsOf: editionPath)) as? [String: Any]
        guard let cloudURL = configuration?["cloud_url"] as? String, !cloudURL.isEmpty else {
            throw BundledProjectError(detail: localized("应用版本配置无效。", "The application version configuration is invalid."))
        }
        let base = (supportRoot ?? defaultSupportRoot()).standardizedFileURL
        if manager.fileExists(atPath: base.path),
           try manager.attributesOfItem(atPath: base.path)[.type] as? FileAttributeType != .typeDirectory {
            throw BundledProjectError(detail: localized("应用支持目录不可用。", "The Application Support folder is unavailable."))
        }
        try manager.createDirectory(at: base, withIntermediateDirectories: true)
        let lockPath = base.appendingPathComponent(".karahime-bundle.lock")
        let descriptor = open(lockPath.path, O_CREAT | O_RDWR | O_NOFOLLOW, S_IRUSR | S_IWUSR)
        guard descriptor >= 0 else { throw BundledProjectError(detail: localized("无法锁定应用支持目录。", "Unable to lock the Application Support folder.")) }
        defer { flock(descriptor, LOCK_UN); close(descriptor) }
        guard flock(descriptor, LOCK_EX) == 0 else { throw BundledProjectError(detail: localized("无法锁定应用支持目录。", "Unable to lock the Application Support folder.")) }
        // Every packaged build shares one workspace, so runtime downloads, models and songs are installed once.
        let project = base.appendingPathComponent("Commercial", isDirectory: true)
        if manager.fileExists(atPath: project.path),
           try manager.attributesOfItem(atPath: project.path)[.type] as? FileAttributeType != .typeDirectory {
            throw BundledProjectError(detail: localized("应用运行目录不可用。", "The application runtime folder is unavailable."))
        }
        try manager.createDirectory(at: project, withIntermediateDirectories: true)
        let manifest = project.appendingPathComponent(bundledProjectManifest)
        let previous = manager.fileExists(atPath: manifest.path) ? try managedProjectFiles(project) : []
        let obsolete = Set(previous).subtracting(files)
        // Validate every managed source and destination before publishing any update.
        for file in files {
            _ = try managedProjectPath(file, in: source, required: true)
            _ = try managedProjectPath(file, in: project)
        }
        for file in obsolete { _ = try managedProjectPath(file, in: project) }
        for file in files {
            let input = source.appendingPathComponent(file)
            let output = project.appendingPathComponent(file)
            let data = try Data(contentsOf: input)
            if (try? Data(contentsOf: output)) != data {
                try manager.createDirectory(at: output.deletingLastPathComponent(), withIntermediateDirectories: true)
                try data.write(to: output, options: .atomic)
            }
            let permissions = try manager.attributesOfItem(atPath: input.path)[.posixPermissions] as? NSNumber
            if let permissions, try manager.attributesOfItem(atPath: output.path)[.posixPermissions] as? NSNumber != permissions {
                try manager.setAttributes([.posixPermissions: permissions], ofItemAtPath: output.path)
            }
        }
        for file in obsolete {
            let path = project.appendingPathComponent(file)
            if manager.fileExists(atPath: path.path) { try manager.removeItem(at: path) }
        }
        let manifestData = try Data(contentsOf: source.appendingPathComponent(bundledProjectManifest))
        if (try? Data(contentsOf: manifest)) != manifestData { try manifestData.write(to: manifest, options: .atomic) }
        return project.resolvingSymlinksInPath()
    } catch let error as BundledProjectError {
        throw error
    } catch {
        throw BundledProjectError(detail: localized("无法复制或更新应用文件（\(error.localizedDescription)）。", "Unable to copy or update application files (\(error.localizedDescription))."))
    }
}

func isProjectFolder(_ url: URL) -> Bool {
    let manage = url.appendingPathComponent("scripts/manage.sh")
    let manifest = url.appendingPathComponent("pyproject.toml")
    guard FileManager.default.fileExists(atPath: manage.path),
          let text = try? String(contentsOf: manifest, encoding: .utf8) else { return false }
    return text.range(of: "(?m)^name\\s*=\\s*[\"'](?:karahime|karoki)[\"']\\s*$", options: .regularExpression) != nil
}

func resolvedProject(_ candidate: URL) -> URL {
    if isProjectFolder(candidate) { return candidate }
    var stale = false
    if let bookmark = UserDefaults.standard.data(forKey: "KaraHimeProjectBookmark"),
       let saved = try? URL(resolvingBookmarkData: bookmark, options: [.withoutUI],
                            relativeTo: nil, bookmarkDataIsStale: &stale), isProjectFolder(saved) {
        return saved
    }
    return candidate
}

enum LocalDataReset: String {
    case downloads, all, signout
}

struct LocalDataResetError: LocalizedError {
    let detail: String
    var errorDescription: String? { detail }
}

let appBundleIdentifiers = ["local.karahime.launcher", "local.karahime.player"]

func localDataResetLevel(_ url: URL) -> LocalDataReset? {
    let components = URLComponents(url: url, resolvingAgainstBaseURL: false)
    guard url.scheme?.lowercased() == "karahime", url.host == "reset-local-data", components?.path == "",
          let items = components?.queryItems, items.count == 1, items[0].name == "level" else { return nil }
    return items[0].value.flatMap(LocalDataReset.init(rawValue:))
}

/// The shared packaged workspace when `project` is it; a developer checkout never qualifies.
func managedWorkspace(project: URL, supportRoot: URL = defaultSupportRoot()) -> URL? {
    let workspace = supportRoot.appendingPathComponent("Commercial", isDirectory: true)
    guard (try? FileManager.default.attributesOfItem(atPath: workspace.path))?[.type] as? FileAttributeType == .typeDirectory,
          project.resolvingSymlinksInPath().standardizedFileURL.path
            == workspace.resolvingSymlinksInPath().standardizedFileURL.path else { return nil }
    return workspace
}

/// Whether any other process runs an executable inside `workspace`, such as its Python, tools or player.
func workspaceProcessRunning(_ workspace: URL) -> Bool {
    let prefix = workspace.resolvingSymlinksInPath().path + "/"
    var pids = [pid_t](repeating: 0, count: Int(proc_listallpids(nil, 0)) + 256)
    let count = Int(proc_listallpids(&pids, Int32(pids.count * MemoryLayout<pid_t>.size)))
    var buffer = [CChar](repeating: 0, count: 4 * Int(MAXPATHLEN))
    return pids.prefix(max(0, count)).contains { pid in
        pid > 0 && pid != getpid() && proc_pidpath(pid, &buffer, UInt32(buffer.count)) > 0
            && URL(fileURLWithPath: String(cString: buffer)).resolvingSymlinksInPath().path.hasPrefix(prefix)
    }
}

/// Delete one reset level's files. Call only after the service and player have stopped.
func removeLocalData(_ level: LocalDataReset, project: URL, supportRoot: URL = defaultSupportRoot(),
                     library: URL = FileManager.default.homeDirectoryForCurrentUser
                        .appendingPathComponent("Library", isDirectory: true)) throws {
    guard let workspace = managedWorkspace(project: project, supportRoot: supportRoot) else {
        throw LocalDataResetError(detail: localized("只能清除 KaraHime 应用支持目录中的数据。", "Only data in the KaraHime Application Support folder can be cleared."))
    }
    let manager = FileManager.default
    let names = level == .downloads
        ? [".venv", "data/tools", "data/browsers", "data/browser", "data/models", "data/media", "data/assets",
           "data/player", "data/controller/subtitles", "data/controller/comparison-audio"]
        : [""]
    var targets: [URL] = []
    for name in names {
        // A linked parent would redirect deletion outside the workspace; a linked target is removed as a link.
        var path = workspace
        for part in name.split(separator: "/").dropLast() {
            path.appendPathComponent(String(part))
            if (try? manager.attributesOfItem(atPath: path.path))?[.type] as? FileAttributeType == .typeSymbolicLink {
                throw LocalDataResetError(detail: localized("应用数据路径被链接占用：\(name)。", "An application data path is a link: \(name)."))
            }
        }
        targets.append(name.isEmpty ? workspace : workspace.appendingPathComponent(name))
    }
    for identifier in appBundleIdentifiers {
        targets.append(library.appendingPathComponent("Caches/\(identifier)"))
        if level != .downloads {
            targets.append(library.appendingPathComponent("WebKit/\(identifier)"))
            targets.append(library.appendingPathComponent("HTTPStorages/\(identifier)"))
        }
    }
    for target in targets where (try? manager.attributesOfItem(atPath: target.path)) != nil {
        try manager.removeItem(at: target)
    }
    guard level != .downloads else { return }
    let leftovers = Set([".karahime-bundle.lock", ".DS_Store"])
    if let remaining = try? manager.contentsOfDirectory(atPath: supportRoot.path), Set(remaining).isSubset(of: leftovers) {
        try manager.removeItem(at: supportRoot)
    }
}

struct LauncherResult {
    let status: String
    let setupKind: String
    let downloadBytes: Int64?
    let message: String?
    let logPath: String?
    let setupLogPath: String?
    let installed: Bool
    let port: Int

    init(_ value: [String: Any]) {
        status = value["status"] as? String ?? "error"
        let setup = value["setup"] as? [String: Any] ?? [:]
        setupKind = setup["kind"] as? String == "update" ? "update" : "first"
        downloadBytes = (setup["download_bytes"] as? NSNumber)?.int64Value
        message = value["message"] as? String
        logPath = value["log_path"] as? String
        setupLogPath = value["setup_log_path"] as? String
        installed = value["installed"] as? Bool ?? true
        port = value["port"] as? Int ?? 8080
    }
}

struct InstallationProgress {
    private struct Download: Decodable {
        let downloaded_bytes: Int64
        let total_bytes: Int64
        let finished: Bool
    }

    static var stages: [String] { [localized("准备运行环境", "Preparing runtime"), localized("安装应用组件", "Installing components"), localized("下载搜索组件", "Downloading search components"), localized("下载播放器", "Downloading player"), localized("清理旧版资源", "Removing resources of earlier versions"), localized("完成安装检查", "Finishing installation checks")] }
    var stage = 0
    var fraction: Double?
    var downloadedBytes: Int64?
    var totalBytes: Int64?
    var finished = false
    var setupMessage: String?

    init(log: String) {
        let percent = try! NSRegularExpression(pattern: "([0-9]+(?:\\.[0-9]+)?)%")
        for raw in log.components(separatedBy: .newlines) {
            let line = raw.trimmingCharacters(in: .whitespaces)
            if line.hasPrefix("[SetupStage] ") {
                let parts = line.dropFirst("[SetupStage] ".count).split(separator: "/")
                if parts.count == 2, let index = Int(parts[0]), let count = Int(parts[1]),
                   count == Self.stages.count, (1...count).contains(index) {
                    stage = index
                    fraction = nil
                    downloadedBytes = nil
                    totalBytes = nil
                    finished = false
                    setupMessage = nil
                }
            } else if line.hasPrefix("[Setup] ") {
                setupMessage = String(line.dropFirst("[Setup] ".count).prefix(300))
            } else if stage > 0 && line.hasPrefix("[Download] "),
                      let data = String(line.dropFirst("[Download] ".count)).data(using: .utf8),
                      let value = try? JSONDecoder().decode(Download.self, from: data),
                      value.downloaded_bytes >= 0, value.total_bytes >= 0 {
                downloadedBytes = value.downloaded_bytes
                totalBytes = value.total_bytes
                fraction = value.total_bytes > 0 ? min(1, Double(value.downloaded_bytes) / Double(value.total_bytes)) : nil
                finished = value.finished
            } else if [1, 3].contains(stage) && (line.contains("#") || line.contains("|")),
                      let match = percent.firstMatch(in: line, range: NSRange(line.startIndex..., in: line)),
                      let range = Range(match.range(at: 1), in: line), let value = Double(line[range]),
                      (0...100).contains(value) {
                fraction = value / 100
                downloadedBytes = nil
                totalBytes = nil
                finished = value == 100
            }
        }
    }

    static func read(project: URL) -> InstallationProgress? {
        let path = project.appendingPathComponent("data/controller/setup.log")
        guard let file = try? FileHandle(forReadingFrom: path) else { return nil }
        defer { try? file.close() }
        guard let size = try? file.seekToEnd() else { return nil }
        do {
            try file.seek(toOffset: size > 262_144 ? size - 262_144 : 0)
            let data = try file.read(upToCount: 262_144) ?? Data()
            let value = InstallationProgress(log: String(decoding: data, as: UTF8.self))
            return value.stage > 0 || value.setupMessage != nil ? value : nil
        } catch { return nil }
    }

    var title: String { stage > 0 ? Self.stages[stage - 1] + "…" : localized("正在准备本地环境…", "Preparing the local environment…") }
    var detail: String {
        var text = localized("第 \(stage)/\(Self.stages.count) 步", "Step \(stage) of \(Self.stages.count)")
        if let received = downloadedBytes {
            let current = ByteCountFormatter.string(fromByteCount: received, countStyle: .file)
            if let total = totalBytes, total > 0 {
                text += " · \(current) / \(ByteCountFormatter.string(fromByteCount: total, countStyle: .file))"
            } else { text += localized(" · 已下载 \(current)", " · \(current) downloaded") }
        }
        if let fraction { text += " · \(Int(fraction * 100))%" }
        if finished && fraction == 1 { text += localized(" · 正在安装", " · Installing") }
        return text
    }
}

final class CommandRunner {
    let project: URL
    private let installLock = NSLock()
    private var installation: Process?
    private var installCancelled = false

    func cancelInstallation() {
        installLock.withLock {
            installCancelled = true
            guard let process = installation, process.isRunning else { return }
            let pid = process.processIdentifier
            // Foundation gives each command its own process group on macOS.
            // Stop the installer and its children together, even during a stalled download.
            if getpgid(pid) == pid { kill(-pid, SIGKILL) }
        }
    }

    init(project: URL) { self.project = project.standardizedFileURL }

    func command(_ action: String) throws -> (URL, [String]) {
        guard ["status", "start", "stop", "install", "open"].contains(action) else {
            throw NSError(domain: "KaraHimeLauncher", code: 1)
        }
        let manage = project.appendingPathComponent("scripts/manage.sh")
        guard FileManager.default.fileExists(atPath: manage.path) else {
            throw NSError(domain: "KaraHimeLauncher", code: 2)
        }
        return (URL(fileURLWithPath: "/bin/sh"), [manage.path, action, "--json"])
    }

    func run(_ action: String, completion: @escaping ([String: Any], Int32) -> Void) {
        let installing = action == "install"
        if installing { installLock.withLock { installCancelled = false } }
        DispatchQueue.global(qos: .userInitiated).async {
            do {
                let (executable, arguments) = try self.command(action)
                let process = Process()
                let pipe = Pipe()
                process.executableURL = executable
                process.arguments = arguments
                process.currentDirectoryURL = self.project
                var environment = ProcessInfo.processInfo.environment
                environment["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + (environment["PATH"] ?? "")
                environment["PYTHONUNBUFFERED"] = "1"
                if Bundle.main.bundleURL.pathExtension == "app" {
                    environment["KARAHIME_APP_BUNDLE"] = Bundle.main.bundleURL.path
                }
                process.environment = environment
                process.standardOutput = pipe
                process.standardError = pipe
                if installing {
                    let started = try self.installLock.withLock {
                        guard !self.installCancelled else { return false }
                        try process.run()
                        self.installation = process
                        return true
                    }
                    guard started else {
                        DispatchQueue.main.async { completion(["status": "not_installed"], 1) }
                        return
                    }
                } else {
                    try process.run()
                }
                // Drain throughout installation so verbose setup cannot fill its pipe.
                let output = pipe.fileHandleForReading.readDataToEndOfFile()
                process.waitUntilExit()
                if installing { self.installLock.withLock { self.installation = nil } }
                let lines = String(decoding: output, as: UTF8.self).split(separator: "\n")
                let value = lines.reversed().compactMap { line -> [String: Any]? in
                    guard let bytes = String(line).data(using: .utf8) else { return nil }
                    return (try? JSONSerialization.jsonObject(with: bytes)) as? [String: Any]
                }.first ?? ["status": "error", "message": localized("命令未完成，请查看日志。", "The command did not finish. Check the logs.")]
                DispatchQueue.main.async { completion(value, process.terminationStatus) }
            } catch {
                DispatchQueue.main.async {
                    completion(["status": "error", "message": localized("无法准备应用，请确认整个项目文件夹仍在。", "Unable to prepare the app. Check that the complete project folder is available."), "installed": false], 1)
                }
            }
        }
    }
}

final class DesktopDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKDownloadDelegate, NSMenuItemValidation {
    private var runner: CommandRunner
    private var window: NSWindow!
    private var webView: WKWebView!
    private var preparationView: NSView!
    private var timer: Timer?
    private let stateLabel = NSTextField(labelWithString: localized("正在打开 KaraHime…", "Opening KaraHime…"))
    private let detailLabel = NSTextField(wrappingLabelWithString: "")
    private let spinner = NSProgressIndicator()
    private let installationBar = NSProgressIndicator()
    private let installationLabel = NSTextField(labelWithString: "")
    private let setupLanguage = NSPopUpButton()
    private var chinaMirror: NSButton!
    private var installButton: NSButton!
    private var retryButton: NSButton!
    private var cancelInstallButton: NSButton!
    private var installingLocally = false
    private var cancellingInstallation = false
    private var folderButton: NSButton!
    private var logButton: NSButton!
    private var result = LauncherResult(["status": "stopped", "installed": false])
    private var busy = false
    private var waitingToQuit = false
    private var autoStart = true
    private var managedService = false
    private var playerQuitPending = false
    private var controllerURL: URL?
    private var pageFailed = false
    private var pageLoaded = false
    private var serviceFailed = false
    private var combinedPresentation = false
    private var setupKind = "first"  // what the install button does: a first install or an update
    private var presentationPID: pid_t?
    private var pendingReset: LocalDataReset?
    private var resetBusy = false  // from the confirmation until the reset finishes or is abandoned
    private var signingOut = false
    private var signedOut = false
#if KARAHIME_SPARKLE
    private var updaterController: SPUStandardUpdaterController?
    private var checkForUpdatesMenuItem: NSMenuItem?
    private var updateCheckObservation: NSKeyValueObservation?
    private var versionPolicyTask: URLSessionDataTask?
    private var requiredUpgrade: AppVersionPolicy?
#endif
    private var hasLoadedController: Bool { controllerURL != nil && pageLoaded && !pageFailed }
    private var presentationAvailable: Bool {
        result.status == "running" || (result.status == "starting" && hasLoadedController)
    }

    private let supportRoot: URL
    private let library: URL
    private let clearPreferences: ([String]) -> Void

    init(project: URL, supportRoot: URL = defaultSupportRoot(),
         library: URL = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library", isDirectory: true),
         clearPreferences: @escaping ([String]) -> Void = { $0.forEach(UserDefaults.standard.removePersistentDomain(forName:)) }) {
        runner = CommandRunner(project: resolvedProject(project))
        self.supportRoot = supportRoot
        self.library = library
        self.clearPreferences = clearPreferences
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        if let resource = Bundle.main.url(forResource: "app-icon", withExtension: "png"),
           let icon = NSImage(contentsOf: resource) { NSApp.applicationIconImage = icon }
#if KARAHIME_SPARKLE
        object_setClass(Bundle(for: SPUStandardUpdaterController.self), SparkleLanguageBundle.self)
        updaterController = SPUStandardUpdaterController(startingUpdater: false, updaterDelegate: nil,
                                                       userDriverDelegate: self)
#endif
        makeMenu()
        makeWindow()
#if KARAHIME_SPARKLE
        updaterController?.startUpdater()
        DistributedNotificationCenter.default().addObserver(self, selector: #selector(updateCheckRequested(_:)),
            name: NSNotification.Name("local.karahime.application.check-for-updates"), object: nil,
            suspensionBehavior: .deliverImmediately)
        for name in [NSWindow.didBecomeKeyNotification, NSWindow.didChangeOcclusionStateNotification] {
            NotificationCenter.default.addObserver(self, selector: #selector(keepUpdateWindowAbove(_:)), name: name, object: nil)
        }
#endif
        DistributedNotificationCenter.default().addObserver(self, selector: #selector(presentationChanged(_:)),
            name: NSNotification.Name("local.karahime.presentation.state"), object: nil,
            suspensionBehavior: .deliverImmediately)
        DistributedNotificationCenter.default().addObserver(self, selector: #selector(applicationQuitRequested(_:)),
            name: NSNotification.Name("local.karahime.application.quit"), object: nil,
            suspensionBehavior: .deliverImmediately)
        DistributedNotificationCenter.default().addObserver(self, selector: #selector(localDataResetRequested(_:)),
            name: NSNotification.Name("local.karahime.application.reset-local-data"), object: nil,
            suspensionBehavior: .deliverImmediately)
        checkStartupVersionPolicy()
    }

    private func startServiceObservation() {
        guard !waitingToQuit else { return }
        refresh()
        observeService()
    }

    private func checkStartupVersionPolicy() {
#if KARAHIME_SPARKLE
        guard let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String,
              AppReleaseVersion(version) != nil else { startServiceObservation(); return }
        versionPolicyTask = fetchAppVersionPolicy(from: URL(string: "https://karahime.space/site-assets/version.json")!) {
            [weak self] policy in
            guard let self, !self.waitingToQuit else { return }
            self.versionPolicyTask = nil
            self.applyStartupVersionPolicy(policy, currentVersion: version)
        }
#else
        startServiceObservation()
#endif
    }

#if KARAHIME_SPARKLE
    private func applyStartupVersionPolicy(_ policy: AppVersionPolicy?, currentVersion: String) {
        guard !waitingToQuit else { return }
        guard let policy, let decision = policy.decision(for: currentVersion), decision != .current else {
            startServiceObservation()
            return
        }
        let required = decision == .required
        if required {
            requiredUpgrade = policy
            autoStart = false
            showPreparation(localized("请升级 KaraHime", "Please update KaraHime"), detail: localized("当前版本 \(currentVersion) 已停止支持，请升级到 \(policy.latest_version)。", "Version \(currentVersion) is no longer supported. Update to \(policy.latest_version)."), retry: true)
            retryButton.title = localized("立即升级", "Update Now")
        }
        checkForUpdates()
        if !required { startServiceObservation() }
    }
#endif

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showWindow()
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        sender.orderOut(nil)
        return false
    }

    private func button(_ title: String, _ selector: Selector) -> NSButton {
        let button = NSButton(title: title, target: self, action: selector)
        button.bezelStyle = .rounded
        button.heightAnchor.constraint(greaterThanOrEqualToConstant: 32).isActive = true
        return button
    }

    private func makeWindow() {
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1220, height: 820),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        if let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String,
           !version.isEmpty {
            window.title = "KaraHime v\(version)"
        } else {
            window.title = "KaraHime"
        }
        window.delegate = self
        window.minSize = NSSize(width: 760, height: 540)
        window.isReleasedWhenClosed = false
        window.center()
        if !window.setFrameUsingName("KaraHimeController"), let screen = window.screen ?? NSScreen.main {
            window.setFrame(screen.visibleFrame, display: false)
        }
        window.setFrameAutosaveName("KaraHimeController")
        let content = window.contentView!
        let configuration = WKWebViewConfiguration()
        configuration.mediaTypesRequiringUserActionForPlayback = []
        configuration.userContentController.addUserScript(WKUserScript(
            source: "Object.defineProperty(window, 'karahimeNativeWindow', { value: true });",
            injectionTime: .atDocumentStart, forMainFrameOnly: true))
        if managedWorkspace(project: runner.project, supportRoot: supportRoot) != nil {
            configuration.userContentController.addUserScript(WKUserScript(
                source: "Object.defineProperty(window, 'karahimeLocalReset', { value: true });",
                injectionTime: .atDocumentStart, forMainFrameOnly: true))
        }
        webView = WKWebView(frame: content.bounds, configuration: configuration)
        webView.navigationDelegate = self
        webView.autoresizingMask = [.width, .height]
        webView.isHidden = true
        content.addSubview(webView)

        preparationView = NSView(frame: content.bounds)
        preparationView.autoresizingMask = [.width, .height]
        content.addSubview(preparationView)
        let title = NSTextField(labelWithString: "KaraHime")
        title.font = .systemFont(ofSize: 28, weight: .semibold)
        stateLabel.font = .systemFont(ofSize: 17, weight: .medium)
        detailLabel.textColor = .secondaryLabelColor
        detailLabel.maximumNumberOfLines = 4
        detailLabel.preferredMaxLayoutWidth = 460
        spinner.style = .spinning
        spinner.controlSize = .small
        spinner.isDisplayedWhenStopped = false
        installationBar.style = .bar
        installationBar.minValue = 0
        installationBar.maxValue = 1
        installationBar.isIndeterminate = false
        installationBar.isDisplayedWhenStopped = true
        installationBar.isHidden = true
        installationBar.setAccessibilityLabel(localized("首次安装进度", "Initial installation progress"))
        installationLabel.textColor = .secondaryLabelColor
        installationLabel.font = .monospacedDigitSystemFont(ofSize: 12, weight: .regular)
        installationLabel.isHidden = true
        let state = NSStackView(views: [spinner, stateLabel])
        state.orientation = .horizontal
        state.spacing = 8
        setupLanguage.addItems(withTitles: ["English", "简体中文"])
        setupLanguage.item(at: 0)?.representedObject = "en"
        setupLanguage.item(at: 1)?.representedObject = "zh"
        setupLanguage.target = self
        setupLanguage.action = #selector(changeSetupLanguage)
        setupLanguage.setAccessibilityLabel("Language / 语言")
        setupLanguage.selectItem(at: NativeLanguage.code == "zh" ? 1 : 0)
        chinaMirror = NSButton(checkboxWithTitle: localized("使用中国大陆安装源", "Use mainland China installation mirrors"),
                               target: self, action: #selector(changeSetupLanguage))
        installButton = button(localized("安装并打开", "Install and Open"), #selector(installAndStart))
        cancelInstallButton = button(localized("取消安装", "Cancel Installation"), #selector(cancelInstallation))
        retryButton = button(localized("重试", "Retry"), #selector(retry))
        folderButton = button(localized("选择项目文件夹", "Choose Project Folder"), #selector(selectProject))
        logButton = button(localized("查看日志", "View Logs"), #selector(openLog))
        let actions = NSStackView(views: [installButton, cancelInstallButton, retryButton, folderButton, logButton])
        actions.orientation = .horizontal
        actions.spacing = 10
        let stack = NSStackView(views: [title, state, detailLabel, setupLanguage, chinaMirror, installationBar, installationLabel, actions])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 18
        stack.translatesAutoresizingMaskIntoConstraints = false
        preparationView.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.centerXAnchor.constraint(equalTo: preparationView.centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: preparationView.centerYAnchor),
            stack.widthAnchor.constraint(equalToConstant: 460),
            installationBar.widthAnchor.constraint(equalTo: stack.widthAnchor)
        ])
        showPreparation(localized("正在打开 KaraHime…", "Opening KaraHime…"), progress: true)
        showWindow()
    }

    private func menuItem(_ title: String, _ action: Selector, key: String = "", target: AnyObject? = nil) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: action, keyEquivalent: key)
        item.target = target
        return item
    }

    private func makeMenu() {
        let mainMenu = NSMenu()
        let appMenu = NSMenu(title: "KaraHime")
        appMenu.addItem(menuItem(localized("设置…", "Settings…"), #selector(openSettings), key: ",", target: self))
#if KARAHIME_SPARKLE
        if updaterController != nil {
            let item = menuItem(localized("检查更新…", "Check for Updates…"), #selector(checkForUpdates(_:)), target: self)
            appMenu.addItem(item)
            checkForUpdatesMenuItem = item
        }
#endif
        appMenu.addItem(.separator())
        appMenu.addItem(menuItem(localized("运行日志…", "Application Logs…"), #selector(openServerLog), target: self))
        appMenu.addItem(menuItem(localized("安装日志…", "Installation Logs…"), #selector(openSetupLog), target: self))
        appMenu.addItem(.separator())
        appMenu.addItem(menuItem(localized("隐藏 KaraHime", "Hide KaraHime"), #selector(NSApplication.hide(_:)), key: "h", target: NSApp))
        appMenu.addItem(.separator())
        appMenu.addItem(menuItem(localized("退出 KaraHime", "Quit KaraHime"), #selector(NSApplication.terminate(_:)), key: "q", target: NSApp))
        let editMenu = NSMenu(title: localized("编辑", "Edit"))
        for (title, action, key) in [(localized("撤销", "Undo"), "undo:", "z"), (localized("剪切", "Cut"), "cut:", "x"),
                                    (localized("复制", "Copy"), "copy:", "c"), (localized("粘贴", "Paste"), "paste:", "v"), (localized("全选", "Select All"), "selectAll:", "a")] {
            editMenu.addItem(menuItem(title, Selector(action), key: key))
        }
        let windowMenu = NSMenu(title: localized("窗口", "Window"))
        windowMenu.addItem(menuItem(localized("最小化", "Minimize"), #selector(NSWindow.performMiniaturize(_:)), key: "m"))
        windowMenu.addItem(menuItem(localized("缩放", "Zoom"), #selector(NSWindow.performZoom(_:))))
        windowMenu.addItem(menuItem(localized("关闭", "Close"), #selector(NSWindow.performClose(_:)), key: "w"))
        windowMenu.addItem(.separator())
        windowMenu.addItem(menuItem(localized("显示播放窗口", "Show Playback Window"), #selector(showPlaybackWindow), target: self))
        windowMenu.addItem(menuItem(localized("重新载入", "Reload"), #selector(retry), key: "r", target: self))
        let helpMenu = NSMenu(title: localized("帮助", "Help"))
        helpMenu.addItem(menuItem(localized("报告问题…", "Report an Issue…"), #selector(reportIssue), target: self))
        helpMenu.addItem(menuItem(localized("联系支持…", "Contact Support…"), #selector(contactSupport), target: self))
        for menu in [appMenu, editMenu, windowMenu, helpMenu] {
            let item = NSMenuItem(title: menu.title, action: nil, keyEquivalent: "")
            item.submenu = menu
            mainMenu.addItem(item)
        }
        NSApp.mainMenu = mainMenu
        NSApp.windowsMenu = windowMenu
        NSApp.helpMenu = helpMenu
    }

    private func showPreparation(_ title: String, detail: String = "", progress: Bool = false,
                                 install: Bool = false, retry: Bool = false, folder: Bool = false) {
        webView.isHidden = true
        preparationView.isHidden = false
        stateLabel.stringValue = title
        detailLabel.stringValue = detail
        setupLanguage.isHidden = !install || setupKind != "first"
        chinaMirror.state = NativeLanguage.usesChinaMirror(project: runner.project) ? .on : .off
        // An update cannot reach Settings, so it always offers the mirror.
        chinaMirror.isHidden = !install || (setupKind == "first" && NativeLanguage.code != "zh" && chinaMirror.state == .off)
        cancelInstallButton.isHidden = !installingLocally || cancellingInstallation || waitingToQuit
        installButton.isHidden = !install
        retryButton.isHidden = !retry
        folderButton.isHidden = !folder
        installationBar.isHidden = true
        installationLabel.isHidden = true
        installationBar.stopAnimation(nil)
        if progress { spinner.startAnimation(nil) } else { spinner.stopAnimation(nil) }
    }

    private func showInstallationProgress() {
        guard result.status == "installing", !waitingToQuit, !cancellingInstallation,
              let progress = InstallationProgress.read(project: runner.project), progress.stage > 0 else { return }
        stateLabel.stringValue = progress.title
        detailLabel.stringValue = localized("正在安装 KaraHime 需要的组件，完成后自动打开点歌界面。", "Installing the components KaraHime needs. The song browser will open when ready.")
        installationBar.isHidden = false
        installationLabel.isHidden = false
        installationLabel.stringValue = progress.detail
        installationBar.isIndeterminate = progress.downloadedBytes != nil && progress.fraction == nil && !progress.finished
        if installationBar.isIndeterminate {
            installationBar.startAnimation(nil)
        } else {
            installationBar.stopAnimation(nil)
            installationBar.doubleValue = progress.fraction ?? Double(progress.stage - 1) / Double(InstallationProgress.stages.count)
        }
    }

    private var lastStatusCheck = Date.distantPast

    private func observeService() {
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in self?.refresh() }
    }

    private func refreshLanguage() {
        let language = NativeLanguage.read(project: runner.project)
        guard language != NativeLanguage.code else { return }
        NativeLanguage.configure(project: runner.project)
        makeMenu()
        setupLanguage.selectItem(at: language == "zh" ? 1 : 0)
        cancelInstallButton.title = localized("取消安装", "Cancel Installation")
        installButton.title = localized("安装并打开", "Install and Open")
        retryButton.title = localized("重试", "Retry")
        folderButton.title = localized("选择项目文件夹", "Choose Project Folder")
        logButton.title = localized("查看日志", "View Logs")
        chinaMirror.title = localized("使用中国大陆安装源", "Use mainland China installation mirrors")
        installationBar.setAccessibilityLabel(localized("首次安装进度", "Initial installation progress"))
#if KARAHIME_SPARKLE
        if requiredUpgrade != nil { retryButton.title = localized("立即升级", "Update Now") }
#endif
    }

    @objc private func changeSetupLanguage() {
        guard let language = setupLanguage.selectedItem?.representedObject as? String else { return }
        guard saveSetupLanguage(language) else {
            setupLanguage.selectItem(at: NativeLanguage.code == "zh" ? 1 : 0)
            chinaMirror.state = NativeLanguage.usesChinaMirror(project: runner.project) ? .on : .off
            return
        }
        refreshLanguage()
        showPreparation(setupTitle(), detail: setupDetail(result.downloadBytes), install: true)
    }

    private func saveSetupLanguage(_ language: String) -> Bool {
        do {
            try NativeLanguage.save(language, project: runner.project, useChinaMirror: chinaMirror.state == .on)
            return true
        } catch {
            let alert = NSAlert(error: error)
            alert.messageText = localized("无法保存安装设置", "Unable to Save Installation Settings")
            alert.beginSheetModal(for: window)
            return false
        }
    }

    private func showController() {
        preparationView.isHidden = true
        webView.isHidden = false
        spinner.stopAnimation(nil)
        installationBar.stopAnimation(nil)
    }

    private func receive(_ value: [String: Any]) {
        refreshLanguage()
        // Periodic status checks skip uv. Keep the update prompt that start
        // discovered until the user starts setup or another installer begins.
        if !waitingToQuit && !autoStart && result.status == "not_installed" && result.setupKind == "update"
            && value["status"] as? String == "stopped" {
            return
        }
        result = LauncherResult(value)
        // A service left from another version reports stopped; Quit still stops it.
        if ["running", "starting", "stopping"].contains(result.status) || value["outdated_pid"] != nil { managedService = true }
        if waitingToQuit { finishQuit(); return }
        if !["running", "starting"].contains(result.status) && combinedPresentation {
            combinedPresentation = false
            presentationPID = nil
            showWindow()
        }
        switch result.status {
        case "running":
            autoStart = false
            requestPresentation("status")
            if controllerURL == nil && !pageFailed {
                let url = URL(string: "http://127.0.0.1:\(result.port)/")!
                controllerURL = url
                pageLoaded = false
                showPreparation(localized("正在打开点歌界面…", "Opening the song browser…"), progress: true)
                webView.load(URLRequest(url: url))
            } else if hasLoadedController {
                showController()
            }
        case "not_installed":
            setupKind = result.setupKind
            showPreparation(setupTitle(), detail: setupDetail(result.downloadBytes), install: true)
        case "stopped":
            controllerURL = nil
            if autoStart {
                autoStart = false
                runAction("start")
            } else {
                showPreparation(localized("服务已停止", "Service Stopped"), detail: localized("重新打开以继续点歌。", "Reopen the app to keep choosing songs."), retry: true)
            }
        case "starting" where hasLoadedController:
            // A slow health response does not replace an already usable controller.
            showController()
        case "installing", "starting", "stopping":
            let titles = ["installing": localized("正在准备本地环境…", "Preparing the local environment…"), "starting": localized("正在打开 KaraHime…", "Opening KaraHime…"), "stopping": localized("正在等待服务结束…", "Waiting for the service to stop…")]
            let detail = result.status == "installing" ? installingDetail() : ""
            showPreparation(titles[result.status]!, detail: detail, progress: true)
            if result.status == "installing" { showInstallationProgress() }
        default:
            serviceFailed = true
            let errors = ["port_in_use": localized("端口 8080 正被其他程序占用。关闭占用程序后重试。", "Port 8080 is in use by another app. Close that app and retry."),
                          "startup_failed": localized("应用启动失败，请查看运行日志。", "The app could not start. Check the application logs."), "setup_failed": localized("安装失败，请查看安装日志后重试。", "Installation failed. Check the installation logs and retry."),
                          "process_changed": localized("后台进程已变化，请重试。", "The background process has changed. Retry.")]
            let detail = (value["error"] as? String).flatMap { errors[$0] } ?? result.message ?? localized("请查看日志后重试。", "Check the logs and retry.")
            let setupMessage = value["error"] as? String == "setup_failed"
                ? InstallationProgress.read(project: runner.project)?.setupMessage : nil
            let failureDetail = setupMessage.map { detail + "\n" + $0 } ?? detail
            showPreparation(localized("暂时无法打开 KaraHime", "Unable to Open KaraHime"), detail: failureDetail, retry: true, folder: !isProjectFolder(runner.project))
        }
    }

    private func setupTitle() -> String {
        setupKind == "update" ? localized("需要更新组件", "Update Required Components") : localized("欢迎使用 KaraHime", "Welcome to KaraHime")
    }

    /// What installing will do now: a first install, or an update with its actual download size.
    private func setupDetail(_ bytes: Int64?) -> String {
        guard setupKind == "update" else {
            return localized("首次使用需安装 KaraHime 需要的组件，完成后自动打开点歌界面。",
                             "First, install the components KaraHime needs. The song browser will open when ready.")
        }
        guard let bytes, bytes > 0 else {
            return localized("这个版本需要补充安装一些组件，完成后自动打开点歌界面。",
                             "This version needs a few more components. The song browser will open when ready.")
        }
        let size = bytes >= 1_000_000_000 ? String(format: "%.1f GB", Double(bytes) / 1e9) : "\(max(1, Int((Double(bytes) / 1e6).rounded()))) MB"
        return localized("这个版本需要补充安装组件并下载约 \(size) 的资源，完成后自动打开点歌界面。",
                         "This version needs a few more components and about \(size) of downloads. The song browser will open when ready.")
    }

    private func installingDetail() -> String {
        setupKind == "update" ? localized("正在补充安装组件，可以查看日志了解进度。", "Installing the new components. View the logs for progress.")
            : localized("首次安装可能需要几分钟，可以查看日志了解进度。", "Initial setup may take a few minutes. View the logs for progress.")
    }

    private func refresh() {
        if result.status == "installing" { showInstallationProgress() }
        guard !busy && !waitingToQuit && !serviceFailed && !signingOut else { return }
        // Each check starts several processes; a running service behind a hidden window needs only occasional ones.
        guard result.status != "running" || window.isVisible || Date().timeIntervalSince(lastStatusCheck) >= 10 else { return }
        lastStatusCheck = Date()
        guard isProjectFolder(runner.project) else {
            showPreparation(localized("找不到应用文件", "Application Files Not Found"), detail: localized("请保留完整的 KaraHime 文件夹，或选择文件夹的新位置。", "Keep the complete KaraHime folder, or choose its new location."), folder: true)
            return
        }
        busy = true
        runner.run("status") { [weak self] value, _ in
            guard let self else { return }
            self.busy = false
            self.receive(value)
        }
    }

    private func runAction(_ action: String) {
        busy = true
        installingLocally = action == "install"
        showPreparation(action == "install" ? localized("正在准备本地环境…", "Preparing the local environment…") : localized("正在打开 KaraHime…", "Opening KaraHime…"),
                        detail: action == "install" ? installingDetail() : "", progress: true)
        result = LauncherResult(["status": action == "install" ? "installing" : "starting", "installed": result.installed])
        runner.run(action) { [weak self] value, _ in
            guard let self else { return }
            self.busy = false
            self.installingLocally = false
            if self.cancellingInstallation && !self.waitingToQuit {
                self.cancellingInstallation = false
                self.refresh()
            } else {
                self.receive(value)
            }
        }
    }

    @objc private func cancelInstallation() {
        guard installingLocally, !cancellingInstallation, !waitingToQuit else { return }
        autoStart = false
        cancellingInstallation = true
        showPreparation(localized("正在取消安装…", "Cancelling Installation…"), progress: true)
        runner.cancelInstallation()
    }

    @objc func installAndStart() {
#if KARAHIME_SPARKLE
        guard requiredUpgrade == nil else { return }
#endif
        guard !busy && !waitingToQuit && isProjectFolder(runner.project) else { return }
        if setupKind == "first" && !saveSetupLanguage(NativeLanguage.code) { return }
        autoStart = true
        pageFailed = false
        serviceFailed = false
        runAction("install")
    }

    @objc func retry() {
#if KARAHIME_SPARKLE
        if requiredUpgrade != nil { checkForUpdates(); return }
#endif
        guard !busy && !waitingToQuit else { return }
        autoStart = true
        pageFailed = false
        serviceFailed = false
        controllerURL = nil
        refresh()
    }

    @objc func openSettings() {
        if combinedPresentation && nativePlayer() != nil {
            requestPresentation("settings")
            return
        }
        guard !webView.isHidden else { return }
        webView.evaluateJavaScript("document.getElementById('settings-open')?.click()", completionHandler: nil)
    }

    @objc func showWindow() {
        if combinedPresentation && presentationAvailable && nativePlayer() != nil && !waitingToQuit {
            requestPresentation("show")
            return
        }
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    @objc private func showPlaybackWindow() {
        guard presentationAvailable, nativePlayer() != nil else { return }
        requestPresentation("show")
    }

    func validateMenuItem(_ menuItem: NSMenuItem) -> Bool {
        if menuItem.action == #selector(showPlaybackWindow) {
            return presentationAvailable && !waitingToQuit && nativePlayer() != nil
        }
        return true
    }

    private func nativePlayer(_ pid: pid_t? = nil) -> NSRunningApplication? {
        guard let pid = pid ?? presentationPID, let app = NSRunningApplication(processIdentifier: pid),
              !app.isTerminated, let executable = app.executableURL else { return nil }
        let expected = runner.project.appendingPathComponent("data/tools/mpv/mpv.app/Contents/MacOS/mpv")
        return executable.resolvingSymlinksInPath() == expected.resolvingSymlinksInPath() ? app : nil
    }

    private func requestPresentation(_ action: String) {
        guard presentationAvailable && !waitingToQuit else { return }
        DistributedNotificationCenter.default().postNotificationName(
            NSNotification.Name("local.karahime.presentation.command"), object: String(result.port),
            userInfo: ["action": action], deliverImmediately: true)
    }

    @objc private func applicationQuitRequested(_ notification: Notification) {
        guard Thread.isMainThread else {
            DispatchQueue.main.async { [weak self] in self?.applicationQuitRequested(notification) }
            return
        }
        guard !waitingToQuit, notification.object as? String == String(result.port),
              let number = notification.userInfo?["pid"] as? NSNumber, number.intValue > 1,
              number.int64Value <= Int64(Int32.max), nativePlayer(number.int32Value) != nil else { return }
        playerQuitPending = true
        DistributedNotificationCenter.default().postNotificationName(
            NSNotification.Name("local.karahime.presentation.command"), object: String(result.port),
            userInfo: ["action": "quit_ack"], deliverImmediately: true)
        // Start termination outside a main-dispatch callback so asynchronous cleanup can reply.
        NSApp.perform(#selector(NSApplication.terminate(_:)), with: nil, afterDelay: 0)
    }

    @objc private func presentationChanged(_ notification: Notification) {
        guard Thread.isMainThread else {
            DispatchQueue.main.async { [weak self] in self?.presentationChanged(notification) }
            return
        }
        guard presentationAvailable, !waitingToQuit, notification.object as? String == String(result.port),
              let mode = notification.userInfo?["mode"] as? String, ["separate", "split"].contains(mode),
              let number = notification.userInfo?["pid"] as? NSNumber, number.intValue > 1,
              number.int64Value <= Int64(Int32.max), nativePlayer(number.int32Value) != nil else { return }
        let wasCombined = combinedPresentation
        presentationPID = number.int32Value
        combinedPresentation = mode == "split"
        if combinedPresentation {
            window.orderOut(nil)
            if !wasCombined { requestPresentation("show") }
        } else if wasCombined {
            showWindow()
        }
    }

    @objc func selectProject() {
        guard !busy && !waitingToQuit && !isProjectFolder(runner.project) else { return }
        let panel = NSOpenPanel()
        panel.title = localized("选择 KaraHime 项目文件夹", "Choose the KaraHime Project Folder")
        panel.prompt = localized("选择", "Choose")
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        guard panel.runModal() == .OK, let folder = panel.url else { return }
        guard isProjectFolder(folder) else {
            showPreparation(localized("找不到应用文件", "Application Files Not Found"), detail: localized("这个文件夹没有完整的 KaraHime 项目。", "This folder does not contain a complete KaraHime project."), folder: true)
            return
        }
        if let bookmark = try? folder.bookmarkData(options: [.minimalBookmark], includingResourceValuesForKeys: nil, relativeTo: nil) {
            UserDefaults.standard.set(bookmark, forKey: "KaraHimeProjectBookmark")
        }
        runner = CommandRunner(project: folder)
        retry()
    }

    @objc func openLog() {
        if result.status == "installing" || !result.installed { openSetupLog() } else { openServerLog() }
    }
    @objc func openServerLog() { openLogFile(result.logPath ?? "data/controller/server.log") }
    @objc func openSetupLog() { openLogFile(result.setupLogPath ?? "data/controller/setup.log") }

    @objc func reportIssue() { openSupportEmail(supportEmailURL(reportIssue: true)) }
    @objc func contactSupport() { openSupportEmail(supportEmailURL(reportIssue: false)) }

#if KARAHIME_SPARKLE
    @objc private func checkForUpdates(_ sender: Any? = nil) {
        guard !waitingToQuit, let updaterController else { return }
        NSApp.activate(ignoringOtherApps: true)
        guard updaterController.updater.canCheckForUpdates else {
            guard updateCheckObservation == nil else { return }
            checkForUpdatesMenuItem?.title = localized("正在准备更新…", "Preparing Update…")
            if requiredUpgrade != nil {
                showPreparation(localized("正在准备更新…", "Preparing Update…"), detail: localized("更新器正在后台检查或下载，准备好后会自动打开更新窗口。", "The updater is checking or downloading in the background. Its window will open when ready."), progress: true)
            }
            updateCheckObservation = updaterController.updater.observe(\.canCheckForUpdates, options: [.new]) {
                [weak self] _, change in
                guard change.newValue == true else { return }
                // Sparkle may still be changing sessions inside the KVO callback.
                DispatchQueue.main.async { [weak self] in
                    guard let self, self.updateCheckObservation != nil else { return }
                    self.checkForUpdates()
                }
            }
            return
        }
        updateCheckObservation?.invalidate()
        updateCheckObservation = nil
        checkForUpdatesMenuItem?.title = localized("检查更新…", "Check for Updates…")
        if let policy = requiredUpgrade {
            showPreparation(localized("请升级 KaraHime", "Please update KaraHime"), detail: localized("请升级到 \(policy.latest_version) 后继续使用。", "Update to \(policy.latest_version) to continue."), retry: true)
            retryButton.title = localized("立即升级", "Update Now")
        }
        updaterController.checkForUpdates(nil)
    }

    // The room loads while an update is pending; keep Sparkle's prompts above it and the split player.
    @objc private func keepUpdateWindowAbove(_ notification: Notification) {
        guard let shown = notification.object as? NSWindow, shown !== window, shown.isVisible,
              shown.level == .normal, let controller = shown.windowController,
              ["SUUpdateAlert", "SUStatusController", "SUUpdatePermissionPrompt"].contains(String(describing: type(of: controller)))
        else { return }
        shown.level = .floating
    }

    @objc private func updateCheckRequested(_ notification: Notification) {
        guard Thread.isMainThread else {
            DispatchQueue.main.async { [weak self] in self?.updateCheckRequested(notification) }
            return
        }
        guard notification.object as? String == String(result.port) else { return }
        checkForUpdates()
    }
#endif

    private func openSupportEmail(_ url: URL) {
        guard NSWorkspace.shared.urlForApplication(toOpen: url) != nil,
              NSWorkspace.shared.open(url) else {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(supportEmailAddress, forType: .string)
            let alert = NSAlert()
            alert.messageText = localized("无法打开邮件应用", "Unable to Open Mail")
            alert.informativeText = localized("支持邮箱已复制：\(supportEmailAddress)", "Support email copied: \(supportEmailAddress)")
            alert.addButton(withTitle: localized("好", "OK"))
            NSApp.activate(ignoringOtherApps: true)
            if window.isVisible { alert.beginSheetModal(for: window) }
            else { alert.runModal() }
            return
        }
    }

    private func openLogFile(_ path: String) {
        let url = path.hasPrefix("/") ? URL(fileURLWithPath: path) : runner.project.appendingPathComponent(path)
        guard FileManager.default.fileExists(atPath: url.path), NSWorkspace.shared.open(url) else {
            let alert = NSAlert()
            alert.messageText = localized("日志文件尚未生成或无法打开", "The log file is not available yet or could not be opened.")
            alert.beginSheetModal(for: window)
            return
        }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard !waitingToQuit && !pageFailed else { return }
        pageLoaded = true
        guard result.status == "running" else { return }
        showController()
        window.makeFirstResponder(webView)
    }

    private func pageLoadFailed(_ error: Error? = nil) {
        if let error = error as NSError?, error.code == NSURLErrorCancelled { return }
        guard !waitingToQuit else { return }
        pageFailed = true
        showPreparation(localized("点歌界面加载失败", "Unable to Load the Song Browser"), detail: localized("请重新载入界面；如果仍然失败，可以查看运行日志。", "Reload the song browser. If it still fails, check the application logs."), retry: true)
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) { pageLoadFailed(error) }
    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) { pageLoadFailed(error) }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { pageLoadFailed() }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url else { decisionHandler(.cancel); return }
        if url.scheme?.lowercased() == "karahime" {
            decisionHandler(.cancel)
            let source = navigationAction.sourceFrame.request.url
            guard navigationAction.navigationType == .linkActivated, let controllerURL,
                  source?.scheme == controllerURL.scheme, source?.host == controllerURL.host,
                  source?.port == controllerURL.port else { return }
#if KARAHIME_SPARKLE
            if url.absoluteString == "karahime://check-for-updates" { checkForUpdates() }
#endif
            if let level = localDataResetLevel(url) { confirmLocalDataReset(level) }
            return
        }
        if navigationAction.navigationType == .linkActivated && url.scheme?.lowercased() == "mailto" {
            decisionHandler(.cancel)
            openSupportEmail(url)
            return
        }
        guard let controllerURL else { decisionHandler(.cancel); return }
        let challengeHost = url.scheme == "https" && url.host == "challenges.cloudflare.com"
            && (url.port == nil || url.port == 443) && url.user == nil && url.password == nil
            && url.path.hasPrefix("/cdn-cgi/challenge-platform/")
        let source = navigationAction.sourceFrame.request.url
        let localSource = source?.scheme == controllerURL.scheme && source?.host == controllerURL.host
            && source?.port == controllerURL.port
        let challengeSource = source?.scheme == "https" && source?.host == "challenges.cloudflare.com"
            && (source?.port == nil || source?.port == 443) && source?.user == nil && source?.password == nil
        let challengeDocument = ["about:blank", "about:srcdoc"].contains(url.absoluteString)
            && (localSource || challengeSource)
        if navigationAction.targetFrame?.isMainFrame == false && (challengeHost || challengeDocument) {
            decisionHandler(.allow)
            return
        }
        let local = url.scheme == controllerURL.scheme && url.host == controllerURL.host && url.port == controllerURL.port
        let localBlob = url.absoluteString.hasPrefix("blob:" + controllerURL.absoluteString)
        if local || localBlob {
            decisionHandler(navigationAction.shouldPerformDownload ? .download : .allow)
        } else {
            decisionHandler(.cancel)
            if navigationAction.navigationType == .linkActivated && ["http", "https"].contains(url.scheme ?? "") {
                NSWorkspace.shared.open(url)
            }
        }
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = suggestedFilename
        panel.beginSheetModal(for: window) { answer in completionHandler(answer == .OK ? panel.url : nil) }
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        guard !waitingToQuit && (error as NSError).code != NSURLErrorCancelled else { return }
        let alert = NSAlert()
        alert.messageText = localized("无法保存录音", "Unable to Save Recording")
        alert.informativeText = localized("请重试下载。", "Retry the download.")
        alert.beginSheetModal(for: window)
    }

    /// The combined layout hides this window, so its alerts are app-modal there.
    private func present(_ alert: NSAlert, completion: @escaping (NSApplication.ModalResponse) -> Void = { _ in }) {
        if window.isVisible {
            alert.beginSheetModal(for: window, completionHandler: completion)
        } else {
            NSApp.activate(ignoringOtherApps: true)
            completion(alert.runModal())
        }
    }

    /// The combined player window forwards its settings click with this owner's port.
    @objc private func localDataResetRequested(_ notification: Notification) {
        guard Thread.isMainThread else {
            DispatchQueue.main.async { [weak self] in self?.localDataResetRequested(notification) }
            return
        }
        guard notification.object as? String == String(result.port), let text = notification.userInfo?["url"] as? String,
              let url = URL(string: text), let level = localDataResetLevel(url) else { return }
        confirmLocalDataReset(level)
    }

    private func confirmLocalDataReset(_ level: LocalDataReset) {
        guard !waitingToQuit, !resetBusy, managedWorkspace(project: runner.project, supportRoot: supportRoot) != nil else { return }
        resetBusy = true
        let alert = NSAlert()
        alert.alertStyle = .warning
        switch level {
        case .downloads:
            alert.messageText = localized("清除下载内容？", "Clear Downloaded Content?")
            alert.informativeText = localized("将删除 Python 运行环境、工具、搜索浏览器和歌曲缓存。录音、点歌历史、设置和订阅登录会保留。KaraHime 会退出，下次打开时需要重新安装 KaraHime 需要的组件。",
                                              "This removes the Python runtime, tools, search browser and song cache. Recordings, song history, settings and your subscription sign-in are kept. KaraHime will quit, and the next launch installs the components KaraHime needs again.")
        case .all:
            alert.messageText = localized("清除全部本地数据？", "Clear All Local Data?")
            alert.informativeText = localized("将删除 KaraHime 在这台 Mac 上的全部数据，包括运行环境、歌曲缓存、录音、点歌历史、设置和日志。订阅登录会保留。KaraHime 会退出，之后可以把 KaraHime 移到废纸篓。此操作无法撤销。",
                                              "This removes all KaraHime data on this Mac, including the runtime, song cache, recordings, song history, settings and logs. Your subscription sign-in is kept. KaraHime will quit, and you can then move it to the Trash. This cannot be undone.")
        case .signout:
            alert.messageText = localized("清除全部数据并退出登录？", "Clear All Data and Sign Out?")
            alert.informativeText = localized("将在这台 Mac 上退出订阅登录，并删除 KaraHime 的全部数据，包括运行环境、歌曲缓存、录音、点歌历史、设置和日志。这不会取消订阅。KaraHime 会退出，之后可以把 KaraHime 移到废纸篓。此操作无法撤销。",
                                              "This signs out of your subscription on this Mac and removes all KaraHime data, including the runtime, song cache, recordings, song history, settings and logs. It does not cancel your subscription. KaraHime will quit, and you can then move it to the Trash. This cannot be undone.")
        }
        let confirm = alert.addButton(withTitle: localized("清除并退出", "Clear and Quit"))
        confirm.hasDestructiveAction = true
        confirm.keyEquivalent = ""
        alert.addButton(withTitle: localized("取消", "Cancel")).keyEquivalent = "\u{1b}"
        present(alert) { [weak self] response in
            guard let self else { return }
            guard response == .alertFirstButtonReturn else { self.resetBusy = false; return }
            if level == .signout { self.signOutBeforeReset() } else { self.startLocalDataReset(level) }
        }
    }

    private func signOutBeforeReset() {
        guard let controllerURL, !waitingToQuit else { resetBusy = false; return }
        signingOut = true
        showPreparation(localized("正在退出登录…", "Signing out…"), progress: true)
        var request = URLRequest(url: controllerURL.appendingPathComponent("api/subscription/logout"))
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = Data("{}".utf8)
        request.timeoutInterval = 30
        URLSession.shared.dataTask(with: request) { [weak self] _, response, error in
            DispatchQueue.main.async {
                guard let self else { return }
                self.signingOut = false
                guard error == nil, let status = (response as? HTTPURLResponse)?.statusCode, (200..<300).contains(status) else {
                    self.resetBusy = false
                    if self.hasLoadedController { self.showController() }
                    let alert = NSAlert()
                    alert.messageText = localized("无法退出登录", "Unable to Sign Out")
                    alert.informativeText = localized("没有清除任何数据。请稍后重试。", "No data was cleared. Try again later.")
                    self.present(alert)
                    return
                }
                self.signedOut = true
                self.startLocalDataReset(.signout)
            }
        }.resume()
    }

    private func startLocalDataReset(_ level: LocalDataReset) {
        pendingReset = level
        // Terminate outside this callback so the stop command's main-queue reply can arrive.
        NSApp.perform(#selector(NSApplication.terminate(_:)), with: nil, afterDelay: 0)
    }

    /// Runs after the service reported stopped, then completes the pending Quit.
    private func performLocalDataReset(_ level: LocalDataReset, attempts: Int = 10) {
        showPreparation(localized("正在清除本地数据…", "Clearing local data…"), progress: true)
        let (project, supportRoot, library) = (runner.project, supportRoot, library)
        let running = workspaceProcessRunning(project)
        // The player and workers exit shortly after the service; give them a few seconds.
        if running && attempts > 0 {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in
                self?.performLocalDataReset(level, attempts: attempts - 1)
            }
            return
        }
        guard !running else {
            finishLocalDataReset(localized("KaraHime 的后台进程仍在运行，没有清除任何数据。", "KaraHime background processes are still running. No data was cleared."))
            return
        }
        let remove = { [weak self] in
            DispatchQueue.global(qos: .userInitiated).async {
                var failure: String?
                do { try removeLocalData(level, project: project, supportRoot: supportRoot, library: library) } catch { failure = error.localizedDescription }
                DispatchQueue.main.async {
                    if failure == nil && level != .downloads { self?.clearPreferences(appBundleIdentifiers) }
                    self?.finishLocalDataReset(failure)
                }
            }
        }
        guard level != .downloads else { remove(); return }
        window.setFrameAutosaveName("")
        WKWebsiteDataStore.default().removeData(ofTypes: WKWebsiteDataStore.allWebsiteDataTypes(),
                                                modifiedSince: .distantPast, completionHandler: remove)
    }

    private func finishLocalDataReset(_ failure: String?) {
        pendingReset = nil
        resetBusy = false
        if let failure {
            let alert = NSAlert()
            alert.messageText = localized("本地数据未完全清除", "Local Data Was Not Fully Cleared")
            alert.informativeText = failure + signedOutNote
            alert.runModal()
        }
        NSApp.reply(toApplicationShouldTerminate: true)
    }

    private var signedOutNote: String {
        signedOut ? localized(" 已在这台 Mac 上退出订阅登录。", " You have been signed out on this Mac.") : ""
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if waitingToQuit { return .terminateLater }
        // An open reset confirmation or sign-out (at most 30 s) is answered before Quit.
        if resetBusy && pendingReset == nil { return .terminateCancel }
        waitingToQuit = true
#if KARAHIME_SPARKLE
        versionPolicyTask?.cancel()
        versionPolicyTask = nil
        updateCheckObservation?.invalidate()
        updateCheckObservation = nil
#endif
        autoStart = false
        timer?.invalidate()
        webView.stopLoading()
        showPreparation(localized("正在关闭 KaraHime…", "Closing KaraHime…"), detail: localized("正在结束播放并保存状态。", "Stopping playback and saving state."), progress: true)
        showWindow()
        if installingLocally { runner.cancelInstallation() }
        if !busy { finishQuit() }
        return .terminateLater
    }

    private func finishQuit() {
        // A player that outlived this app reopens it to quit; that Quit can arrive before any status check has adopted
        // the running service, for example during the startup version check. Check first so the service still stops.
        let adoptService = playerQuitPending && !managedService
        playerQuitPending = false
        if adoptService && isProjectFolder(runner.project) {
            busy = true
            runner.run("status") { [weak self] value, _ in
                guard let self else { return }
                self.busy = false
                self.receive(value)
            }
            return
        }
        // An unsuccessful launch must never stop an unrelated listener or block Quit.
        // A reset always asks the workspace's own service to stop before deleting it.
        guard managedService || pendingReset != nil, isProjectFolder(runner.project) else {
            if pendingReset != nil {
                finishLocalDataReset(localized("找不到应用文件，没有清除任何数据。", "The application files were not found. No data was cleared."))
                return
            }
            DispatchQueue.main.async { NSApp.reply(toApplicationShouldTerminate: true) }
            return
        }
        busy = true
        runner.run("stop") { [weak self] value, code in self?.checkQuit(value, code: code) }
    }

    private func checkQuit(_ value: [String: Any], code: Int32) {
        result = LauncherResult(value)
        if let level = pendingReset, code == 0 && ["stopped", "not_installed"].contains(result.status) {
            performLocalDataReset(level)
        } else if pendingReset != nil && value["error"] as? String == "port_in_use" {
            finishLocalDataReset(localized("服务状态无法确认，没有清除任何数据。", "The service state could not be confirmed. No data was cleared."))
        } else if (code == 0 && ["stopped", "not_installed"].contains(result.status)) || value["error"] as? String == "port_in_use" {
            NSApp.reply(toApplicationShouldTerminate: true)
        } else if code == 0 && ["stopping", "starting"].contains(result.status) {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) { [weak self] in
                self?.runner.run("status") { [weak self] value, code in self?.checkQuit(value, code: code) }
            }
        } else {
            busy = false
            waitingToQuit = false
            pageFailed = true
            let note = pendingReset == nil ? "" : localized(" 没有清除任何数据。", " No data was cleared.") + signedOutNote
            pendingReset = nil
            resetBusy = false
            showPreparation(localized("服务尚未停止", "The Service Has Not Stopped"), detail: (result.message ?? localized("请查看运行日志后再次退出。", "Check the application logs and try quitting again.")) + note, retry: true)
            showWindow()
            NSApp.reply(toApplicationShouldTerminate: false)
            observeService()
        }
    }
}

#if KARAHIME_SPARKLE
extension DesktopDelegate: SPUStandardUserDriverDelegate {
    var supportsGentleScheduledUpdateReminders: Bool { true }

    func standardUserDriverShouldHandleShowingScheduledUpdate(_ update: SUAppcastItem,
                                                              andInImmediateFocus immediateFocus: Bool) -> Bool {
        return false
    }

    func standardUserDriverWillHandleShowingUpdate(_ handleShowingUpdate: Bool, forUpdate update: SUAppcastItem,
                                                   state: SPUUserUpdateState) {
        guard !handleShowingUpdate else { return }
        checkForUpdatesMenuItem?.title = localized("发现更新 \(update.displayVersionString)…", "Update \(update.displayVersionString) Available…")
    }

    func standardUserDriverDidReceiveUserAttention(forUpdate update: SUAppcastItem) {
        checkForUpdatesMenuItem?.title = localized("检查更新…", "Check for Updates…")
    }

    func standardUserDriverWillFinishUpdateSession() {
        checkForUpdatesMenuItem?.title = localized("检查更新…", "Check for Updates…")
    }
}
#endif

let arguments = CommandLine.arguments
let suppliedProject = arguments.firstIndex(of: "--project").flatMap { index in
    index + 1 < arguments.count ? URL(fileURLWithPath: arguments[index + 1], isDirectory: true) : nil
}
let project: URL
do {
    project = try launcherProject(bundleURL: Bundle.main.bundleURL, suppliedProject: suppliedProject)
} catch {
    if arguments.contains("--command") {
        let value = ["status": "error", "message": error.localizedDescription]
        if let data = try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys]) {
            FileHandle.standardOutput.write(data + Data("\n".utf8))
        }
    } else {
        let app = NSApplication.shared
        app.setActivationPolicy(.regular)
        let alert = NSAlert()
        alert.messageText = localized("无法打开 KaraHime", "Unable to Open KaraHime")
        alert.informativeText = error.localizedDescription
        app.activate(ignoringOtherApps: true)
        alert.runModal()
    }
    exit(1)
}
NativeLanguage.configure(project: project)
if let index = arguments.firstIndex(of: "--command"), index + 1 < arguments.count {
    // A windowless contract probe; no AppKit application or service starts implicitly.
    let runner = CommandRunner(project: project)
    runner.run(arguments[index + 1]) { value, code in
        if let data = try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys]) {
            FileHandle.standardOutput.write(data + Data("\n".utf8))
        }
        exit(code)
    }
    dispatchMain()
} else {
    let app = NSApplication.shared
    let delegate = DesktopDelegate(project: project)
    app.delegate = delegate
    app.run()
}
