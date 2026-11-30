import Combine
import Foundation
import WakariCore
import WakariTranscription

/// Drives one capture at a time: idle → recording → finishing → idle (file saved).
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

    public let settings: CaptureSettings
    private var transcriber: LiveTranscriber
    private let device: String
    private let captureApp: String
    private var idleUnloadTask: Task<Void, Never>?

    public init(settings: CaptureSettings, device: String, captureApp: String) {
        self.settings = settings
        self.device = device
        self.captureApp = captureApp
        self.transcriber = Self.makeTranscriber(settings)
        bindTranscriber()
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
                transcript = try await transcriber.stop()
            } catch {
                errorMessage = "Couldn't finish transcribing: \(error.localizedDescription). Saved the live text instead."
            }
            snapshot = TranscriptSnapshot(confirmed: transcript)
            save(transcript: transcript, startedAt: startedAt, endedAt: endedAt)
            phase = .idle
            self.startedAt = nil
            scheduleIdleUnload()
        }
    }

    /// Stop without saving.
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

    private func save(transcript: String, startedAt: Date, endedAt: Date) {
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
        guard !capture.isEmpty else {
            errorMessage = "Nothing was captured, so nothing was saved."
            return
        }
        do {
            lastSaved = try InboxWriter(folder: settings.inboxFolder).write(capture)
            topic = ""
            notes = ""
        } catch {
            errorMessage = "Couldn't save to \(settings.inboxFolder.path): \(error.localizedDescription)"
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
}
