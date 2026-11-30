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
    /// Whether an Anthropic API key is saved in the Keychain. The key itself is only read when a
    /// summary is actually requested, so launching the app (or a rebuild) never triggers a Keychain prompt.
    @Published public private(set) var hasAnthropicAPIKey: Bool
    private var cachedAnthropicKey: String?
    /// What's typed in the API key field before pressing Save (not stored).
    @Published public var anthropicKeyDraft = ""

    /// When a setting was last saved. Settings save as soon as they change; the UI shows this.
    @Published public private(set) var lastSavedAt: Date?

    private func markSaved() { lastSavedAt = Date() }

    /// The knowledge core's web address, for topic suggestions and known names. Empty = off.
    @Published public var knowledgeURL: String { didSet { defaults.set(knowledgeURL, forKey: Keys.knowledgeURL); markSaved() } }

    public let modelsFolder: URL
    /// Last topics and people fetched from the knowledge core.
    public let knowledgeCacheFile: URL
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
        hasAnthropicAPIKey = Keychain.exists(Keys.anthropicKeychainAccount)

        knowledgeURL = defaults.string(forKey: Keys.knowledgeURL) ?? "http://127.0.0.1:8476/knowledge"

        let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        if let override = ProcessInfo.processInfo.environment["WAKARI_MODELS_DIR"], !override.isEmpty {
            modelsFolder = URL(fileURLWithPath: override, isDirectory: true)
        } else {
            modelsFolder = support.appendingPathComponent("Wakari/Models", isDirectory: true)
        }
        knowledgeCacheFile = support.appendingPathComponent("Wakari/knowledge-cache.json")
        stagingFolder = support.appendingPathComponent("Wakari/Staging", isDirectory: true)
    }

    /// Saves (or with nil/empty, removes) the Anthropic API key.
    public func setAnthropicAPIKey(_ key: String?) {
        let trimmed = key?.trimmingCharacters(in: .whitespacesAndNewlines)
        Keychain.set(trimmed, for: Keys.anthropicKeychainAccount)
        cachedAnthropicKey = (trimmed?.isEmpty ?? true) ? nil : trimmed
        hasAnthropicAPIKey = cachedAnthropicKey != nil
        markSaved()
    }

    /// Reads the key from the Keychain once per launch, on first use.
    private func anthropicKey() -> String? {
        if let cachedAnthropicKey { return cachedAnthropicKey }
        guard hasAnthropicAPIKey, let key = Keychain.get(Keys.anthropicKeychainAccount), !key.isEmpty else { return nil }
        cachedAnthropicKey = key
        return key
    }

    /// The summarizer for the current settings, or nil when summaries are off.
    public func makeSummarizer() -> Summarizer? {
        switch summaryProvider {
        case .off:
            return nil
        case .claude:
            let key = anthropicKey() ?? ProcessInfo.processInfo.environment["ANTHROPIC_API_KEY"] ?? ""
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
        static let knowledgeURL = "knowledge.url"
    }
}
