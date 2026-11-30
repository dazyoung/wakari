import Combine
import Foundation
import WakariCore
import WakariKnowledge
import WakariSummary
import WakariTranscription

/// Drives one capture at a time: idle → recording → finishing → idle (file saved), plus the
/// history of saved captures and their summaries.
/// Platform-neutral so the iPhone/iPad app can reuse it with its own shell.
@MainActor
public final class CaptureModel: ObservableObject {
    public enum Phase: Equatable {
        case idle
        case starting
        case recording
        case finishing
    }

    @Published public private(set) var phase: Phase = .idle
    @Published public private(set) var transcriberStatus: TranscriberStatus = .notLoaded
    @Published public private(set) var snapshot = TranscriptSnapshot()
    @Published public private(set) var startedAt: Date?
    @Published public private(set) var lastSaved: URL?
    @Published public var errorMessage: String?

    @Published public var topic: String = ""
    @Published public var notes: String = ""
    /// Files waiting to be saved with the next capture.
    @Published public private(set) var stagedAttachments: [URL] = []

    /// Saved captures in the inbox, newest first.
    @Published public private(set) var history: [InboxEntry] = []
    /// Captures whose summary is being generated.
    @Published public private(set) var summarizing: Set<URL> = []
    /// Last summary error per capture, shown in the history detail.
    @Published public private(set) var summaryErrors: [URL: String] = [:]

    /// Topics and people from the knowledge core (or the last cached copy).
    @Published public private(set) var knowledge = KnowledgeSnapshot.empty
    /// nil when the last refresh worked (or the core is turned off); otherwise why it failed.
    @Published public private(set) var knowledgeError: String?

    public let settings: CaptureSettings
    private var transcriber: LiveTranscriber
    private let device: String
    private let captureApp: String
    private var idleUnloadTask: Task<Void, Never>?
    private var stagingSession = UUID()

    public init(settings: CaptureSettings, device: String, captureApp: String) {
        self.settings = settings
        self.device = device
        self.captureApp = captureApp
        self.transcriber = Self.makeTranscriber(settings)
        self.knowledge = KnowledgeCache(file: settings.knowledgeCacheFile).load()
        bindTranscriber()
    }

    /// Fetch topics and people from the knowledge core. Keeps the cached copy if it's unreachable.
    public func refreshKnowledge() {
        let raw = settings.knowledgeURL.trimmingCharacters(in: .whitespaces)
        guard !raw.isEmpty else { knowledgeError = nil; return }
        guard let url = URL(string: raw.hasSuffix("/") ? String(raw.dropLast()) : raw) else {
            knowledgeError = "That isn't a valid address."
            return
        }
        let cache = KnowledgeCache(file: settings.knowledgeCacheFile)
        Task {
            do {
                let snapshot = try await KnowledgeClient(baseURL: url).fetch()
                knowledge = snapshot
                knowledgeError = nil
                cache.save(snapshot)
            } catch {
                knowledgeError = "Couldn't reach the knowledge core, using the last saved list."
            }
        }
    }

    private static func makeTranscriber(_ settings: CaptureSettings) -> LiveTranscriber {
        WhisperKitTranscriber(
            modelName: settings.modelName,
            language: settings.language,
            modelsFolder: settings.modelsFolder
        )
    }

    private func bindTranscriber() {
        transcriberStatus = transcriber.status
        transcriber.onStatusChange = { [weak self] status in
            self?.transcriberStatus = status
        }
    }

    public var isRecording: Bool { phase == .recording }
    public var modelName: String { transcriber.modelName }

    /// Load the model ahead of time so the first hotkey press starts quickly.
    public func warmUp() {
        Task { try? await transcriber.prepare() }
    }

    /// Swap model if settings changed. Only while idle.
    public func applySettings() {
        guard phase == .idle else { return }
        guard settings.modelName != transcriber.modelName || settings.language != transcriber.language else { return }
        let old = transcriber
        Task { await old.unload() }
        transcriber = Self.makeTranscriber(settings)
        bindTranscriber()
        warmUp()
    }

    // MARK: Recording

    public func toggle() {
        switch phase {
        case .idle: start()
        case .recording: stop()
        case .starting, .finishing: break
        }
    }

    public func start() {
        guard phase == .idle else { return }
        idleUnloadTask?.cancel()
        errorMessage = nil
        lastSaved = nil
        snapshot = TranscriptSnapshot()
        phase = .starting
        transcriber.vocabulary = settings.knowledgeURL.isEmpty ? [] : knowledge.vocabulary()
        Task { [weak self] in
            guard let self else { return }
            do {
                try await transcriber.start { [weak self] snap in
                    self?.snapshot = snap
                }
                startedAt = Date()
                phase = .recording
            } catch {
                errorMessage = error.localizedDescription
                phase = .idle
            }
        }
    }

    public func stop() {
        guard phase == .recording, let startedAt else { return }
        phase = .finishing
        let endedAt = Date()
        Task {
            var transcript = snapshot.combined
            do {
                transcript = knowledge.correctingNames(in: try await transcriber.stop())
            } catch {
                errorMessage = "Couldn't finish transcribing: \(error.localizedDescription). Saved the live text instead."
            }
            snapshot = TranscriptSnapshot(confirmed: transcript)
            let saved = save(transcript: transcript, startedAt: startedAt, endedAt: endedAt)
            phase = .idle
            self.startedAt = nil
            scheduleIdleUnload()
            if let saved { summarize(saved, automatic: true) }
        }
    }

    /// Stop without saving. Staged attachments are kept for the next capture.
    public func discard() {
        guard phase == .recording else { return }
        phase = .finishing
        Task {
            _ = try? await transcriber.stop()
            snapshot = TranscriptSnapshot()
            startedAt = nil
            phase = .idle
            scheduleIdleUnload()
        }
    }

    private func save(transcript: String, startedAt: Date, endedAt: Date) -> URL? {
        let capture = Capture(
            source: .dictation,
            startedAt: startedAt,
            endedAt: endedAt,
            topic: topic,
            transcript: transcript,
            notes: notes,
            transcriptionEngine: transcriber.engineName,
            transcriptionModel: transcriber.modelName,
            language: transcriber.modelName.hasSuffix(".en") ? "en" : transcriber.language,
            device: device,
            captureApp: captureApp
        )
        guard !capture.isEmpty || !stagedAttachments.isEmpty else {
            errorMessage = "Nothing was captured, so nothing was saved."
            return nil
        }
        do {
            let url = try InboxWriter(folder: settings.inboxFolder).write(capture, stagedAttachments: stagedAttachments)
            lastSaved = url
            topic = ""
            notes = ""
            stagedAttachments = []
            try? FileManager.default.removeItem(at: stagingDirectory)
            stagingSession = UUID()
            refreshHistory()
            return url
        } catch {
            errorMessage = "Couldn't save to \(settings.inboxFolder.path): \(error.localizedDescription)"
            return nil
        }
    }

    /// Free the model after a while without use, to keep the menu bar app light.
    private func scheduleIdleUnload() {
        idleUnloadTask?.cancel()
        let minutes = settings.unloadAfterIdleMinutes
        guard minutes > 0 else { return }
        idleUnloadTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: UInt64(minutes) * 60 * 1_000_000_000)
            guard !Task.isCancelled, let self, self.phase == .idle else { return }
            await self.transcriber.unload()
        }
    }

    // MARK: Attachments

    private var stagingDirectory: URL {
        settings.stagingFolder.appendingPathComponent(stagingSession.uuidString, isDirectory: true)
    }

    /// Copy a file (from a file picker or drag and drop) into staging.
    public func addAttachment(copying url: URL) {
        let accessing = url.startAccessingSecurityScopedResource()
        defer { if accessing { url.stopAccessingSecurityScopedResource() } }
        do {
            let dest = try stagingURL(for: url.lastPathComponent)
            try FileManager.default.copyItem(at: url, to: dest)
            stagedAttachments.append(dest)
        } catch {
            errorMessage = "Couldn't attach \(url.lastPathComponent): \(error.localizedDescription)"
        }
    }

    /// Move a file you created (e.g. a fresh screenshot) into staging.
    public func addAttachment(moving url: URL) {
        do {
            let dest = try stagingURL(for: url.lastPathComponent)
            try FileManager.default.moveItem(at: url, to: dest)
            stagedAttachments.append(dest)
        } catch {
            errorMessage = "Couldn't attach \(url.lastPathComponent): \(error.localizedDescription)"
        }
    }

    /// Save raw data (e.g. a pasted image) as an attachment.
    public func addAttachment(data: Data, fileName: String) {
        do {
            let dest = try stagingURL(for: fileName)
            try data.write(to: dest)
            stagedAttachments.append(dest)
        } catch {
            errorMessage = "Couldn't attach \(fileName): \(error.localizedDescription)"
        }
    }

    public func removeAttachment(_ url: URL) {
        stagedAttachments.removeAll { $0 == url }
        try? FileManager.default.removeItem(at: url)
    }

    private func stagingURL(for name: String) throws -> URL {
        let dir = stagingDirectory
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        var candidate = dir.appendingPathComponent(name)
        let stem = (name as NSString).deletingPathExtension
        let ext = (name as NSString).pathExtension
        var n = 2
        while FileManager.default.fileExists(atPath: candidate.path) {
            candidate = dir.appendingPathComponent(ext.isEmpty ? "\(stem)-\(n)" : "\(stem)-\(n).\(ext)")
            n += 1
        }
        return candidate
    }

    // MARK: History and summaries

    public func refreshHistory() {
        let folder = settings.inboxFolder
        Task.detached(priority: .utility) {
            let entries = InboxReader.entries(in: folder)
            await MainActor.run { [weak self] in self?.history = entries }
        }
    }

    /// Saves hand edits to a capture's title, transcript and notes back into its Markdown file.
    /// Everything else (id, times, attachments, front matter) is kept, so the knowledge core sees the
    /// same capture and simply re-indexes it. The summary is regenerated if the text changed.
    @discardableResult
    public func saveEdits(to url: URL, topic: String, transcript: String, notes: String) -> Bool {
        do {
            guard var capture = try CaptureDocument.read(url) else {
                summaryErrors[url] = "Couldn't read this capture to save your changes."
                return false
            }
            let trimmedTopic = topic.trimmingCharacters(in: .whitespacesAndNewlines)
            let newTranscript = transcript.trimmingCharacters(in: .whitespacesAndNewlines)
            let newNotes = notes.trimmingCharacters(in: .whitespacesAndNewlines)
            let textChanged = newTranscript != capture.transcript || newNotes != capture.notes
            guard textChanged || trimmedTopic != (capture.cleanTopic ?? "") else { return true }

            capture.topic = trimmedTopic.isEmpty ? nil : trimmedTopic
            capture.transcript = newTranscript
            capture.notes = newNotes
            capture.editedAt = Date()
            try InboxWriter.update(capture, at: url)
            refreshHistory()
            if textChanged, capture.summary != nil || settings.summaryProvider != .off {
                summarize(url, automatic: true)
            }
            return true
        } catch {
            summaryErrors[url] = "Couldn't save your changes: \(error.localizedDescription)"
            return false
        }
    }

    /// Generate (or regenerate) the summary for a saved capture and write it into the file.
    /// `automatic` is true right after recording: then a missing API key is only a gentle hint.
    public func summarize(_ url: URL, automatic: Bool = false) {
        guard !summarizing.contains(url) else { return }
        guard let summarizer = settings.makeSummarizer() else {
            if !automatic { summaryErrors[url] = "Summaries are off. Turn them on in Settings." }
            return
        }
        summarizing.insert(url)
        summaryErrors[url] = nil
        Task {
            defer { summarizing.remove(url) }
            do {
                guard var capture = try CaptureDocument.read(url) else {
                    summaryErrors[url] = "Couldn't read this capture."
                    return
                }
                guard !capture.transcript.isEmpty || !capture.notes.isEmpty else { return }
                capture.summary = try await summarizer.summarize(capture)
                capture.summaryModel = summarizer.modelLabel
                // The file may have changed while we waited; re-read and only replace the summary.
                if var latest = try CaptureDocument.read(url) {
                    latest.summary = capture.summary
                    latest.summaryModel = capture.summaryModel
                    capture = latest
                }
                try InboxWriter.update(capture, at: url)
                refreshHistory()
            } catch {
                summaryErrors[url] = error.localizedDescription
                if automatic, lastSaved == url, errorMessage == nil {
                    errorMessage = "Saved, but no summary: \(error.localizedDescription)"
                }
            }
        }
    }
}
