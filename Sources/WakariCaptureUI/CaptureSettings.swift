import Combine
import Foundation
import WakariCore
import WakariSummary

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

    @Published public var modelName: String { didSet { defaults.set(modelName, forKey: Keys.model); markSaved() } }
    /// nil = auto-detect (only matters for multilingual models).
    @Published public var language: String? { didSet { defaults.set(language ?? "", forKey: Keys.language); markSaved() } }
    @Published public var inboxFolder: URL { didSet { defaults.set(inboxFolder.path, forKey: Keys.inbox); markSaved() } }
    /// 0 = keep the model loaded forever.
    @Published public var unloadAfterIdleMinutes: Int { didSet { defaults.set(unloadAfterIdleMinutes, forKey: Keys.unload); markSaved() } }

    @Published public var summaryProvider: SummaryProvider { didSet { defaults.set(summaryProvider.rawValue, forKey: Keys.summaryProvider); markSaved() } }
    @Published public var claudeModel: String { didSet { defaults.set(claudeModel, forKey: Keys.claudeModel); markSaved() } }
    @Published public var ollamaURL: String { didSet { defaults.set(ollamaURL, forKey: Keys.ollamaURL); markSaved() } }
    @Published public var ollamaModel: String { didSet { defaults.set(ollamaModel, forKey: Keys.ollamaModel); markSaved() } }
    /// Kept in the Keychain, not UserDefaults. Falls back to the ANTHROPIC_API_KEY environment variable.
    @Published public var anthropicAPIKey: String { didSet { Keychain.set(anthropicAPIKey, for: Keys.anthropicKeychainAccount); markSaved() } }

    /// When a setting was last saved. Settings save as soon as they change; the UI shows this.
    @Published public private(set) var lastSavedAt: Date?

    private func markSaved() { lastSavedAt = Date() }

    public let modelsFolder: URL
    /// Where attachments wait until the capture is saved.
    public let stagingFolder: URL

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

        summaryProvider = defaults.string(forKey: Keys.summaryProvider).flatMap(SummaryProvider.init(rawValue:)) ?? .claude
        claudeModel = defaults.string(forKey: Keys.claudeModel) ?? ClaudeSummarizer.defaultModel
        ollamaURL = defaults.string(forKey: Keys.ollamaURL) ?? OllamaSummarizer.defaultURL.absoluteString
        ollamaModel = defaults.string(forKey: Keys.ollamaModel) ?? OllamaSummarizer.defaultModel
        anthropicAPIKey = Keychain.get(Keys.anthropicKeychainAccount) ?? ""

        let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        if let override = ProcessInfo.processInfo.environment["WAKARI_MODELS_DIR"], !override.isEmpty {
            modelsFolder = URL(fileURLWithPath: override, isDirectory: true)
        } else {
            modelsFolder = support.appendingPathComponent("Wakari/Models", isDirectory: true)
        }
        stagingFolder = support.appendingPathComponent("Wakari/Staging", isDirectory: true)
    }

    /// The summarizer for the current settings, or nil when summaries are off.
    public func makeSummarizer() -> Summarizer? {
        switch summaryProvider {
        case .off:
            return nil
        case .claude:
            let key = anthropicAPIKey.isEmpty ? (ProcessInfo.processInfo.environment["ANTHROPIC_API_KEY"] ?? "") : anthropicAPIKey
            return ClaudeSummarizer(apiKey: key, model: claudeModel.isEmpty ? ClaudeSummarizer.defaultModel : claudeModel)
        case .ollama:
            let url = URL(string: ollamaURL) ?? OllamaSummarizer.defaultURL
            return OllamaSummarizer(baseURL: url, model: ollamaModel.isEmpty ? OllamaSummarizer.defaultModel : ollamaModel)
        }
    }

    private enum Keys {
        static let model = "transcription.model"
        static let language = "transcription.language"
        static let inbox = "inbox.folder"
        static let unload = "transcription.unloadAfterIdleMinutes"
        static let summaryProvider = "summary.provider"
        static let claudeModel = "summary.claude.model"
        static let ollamaURL = "summary.ollama.url"
        static let ollamaModel = "summary.ollama.model"
        static let anthropicKeychainAccount = "anthropic-api-key"
    }
}
