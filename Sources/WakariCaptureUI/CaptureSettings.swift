import Combine
import Foundation
import WakariCore

/// User settings, stored in UserDefaults.
@MainActor
public final class CaptureSettings: ObservableObject {
    /// Models offered in Settings. Sizes are the Core ML download, roughly.
    public static let modelChoices: [(id: String, label: String)] = [
        ("openai_whisper-base.en", "Base (English) · ~140 MB · fastest"),
        ("openai_whisper-small.en", "Small (English) · ~480 MB · better"),
        ("openai_whisper-large-v3-v20240930_turbo_632MB", "Large v3 Turbo · ~630 MB · best, multilingual"),
    ]

    private let defaults: UserDefaults

    @Published public var modelName: String { didSet { defaults.set(modelName, forKey: Keys.model) } }
    /// nil = auto-detect (only matters for multilingual models).
    @Published public var language: String? { didSet { defaults.set(language ?? "", forKey: Keys.language) } }
    @Published public var inboxFolder: URL { didSet { defaults.set(inboxFolder.path, forKey: Keys.inbox) } }
    /// 0 = keep the model loaded forever.
    @Published public var unloadAfterIdleMinutes: Int { didSet { defaults.set(unloadAfterIdleMinutes, forKey: Keys.unload) } }

    public let modelsFolder: URL

    public init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        modelName = defaults.string(forKey: Keys.model) ?? "openai_whisper-base.en"
        let lang = defaults.string(forKey: Keys.language) ?? "en"
        language = lang.isEmpty ? nil : lang
        if let path = defaults.string(forKey: Keys.inbox), !path.isEmpty {
            inboxFolder = URL(fileURLWithPath: (path as NSString).expandingTildeInPath, isDirectory: true)
        } else {
            inboxFolder = InboxWriter.defaultFolder
        }
        unloadAfterIdleMinutes = defaults.object(forKey: Keys.unload) as? Int ?? 15

        let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        if let override = ProcessInfo.processInfo.environment["WAKARI_MODELS_DIR"], !override.isEmpty {
            modelsFolder = URL(fileURLWithPath: override, isDirectory: true)
        } else {
            modelsFolder = support.appendingPathComponent("Wakari/Models", isDirectory: true)
        }
    }

    private enum Keys {
        static let model = "transcription.model"
        static let language = "transcription.language"
        static let inbox = "inbox.folder"
        static let unload = "transcription.unloadAfterIdleMinutes"
    }
}
