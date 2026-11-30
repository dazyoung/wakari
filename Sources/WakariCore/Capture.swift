import Foundation

/// Where a capture came from. Only `.dictation` is produced today; the others are reserved so the
/// inbox format (and the future ingester) doesn't need to change when we add them.
public enum CaptureSource: String, Codable, Sendable, CaseIterable {
    case dictation
    /// Future: Zoom / Meet / Teams audio captured from the system output.
    case meeting
    /// Future: a typed note with no audio.
    case note
}

/// One finished capture session, ready to be written to the inbox.
public struct Capture: Codable, Sendable, Equatable {
    public var id: UUID
    public var source: CaptureSource
    public var startedAt: Date
    public var endedAt: Date
    public var topic: String?
    public var transcript: String
    public var notes: String
    /// e.g. "whisperkit"
    public var transcriptionEngine: String?
    /// e.g. "openai_whisper-base.en"
    public var transcriptionModel: String?
    /// e.g. "en". nil when the model auto-detected or we don't know.
    public var language: String?
    /// e.g. "mac", "iphone", "ipad"
    public var device: String
    /// e.g. "wakari-capture/0.1.0"
    public var captureApp: String

    public init(
        id: UUID = UUID(),
        source: CaptureSource,
        startedAt: Date,
        endedAt: Date,
        topic: String? = nil,
        transcript: String,
        notes: String = "",
        transcriptionEngine: String? = nil,
        transcriptionModel: String? = nil,
        language: String? = nil,
        device: String,
        captureApp: String
    ) {
        self.id = id
        self.source = source
        self.startedAt = startedAt
        self.endedAt = endedAt
        self.topic = topic
        self.transcript = transcript
        self.notes = notes
        self.transcriptionEngine = transcriptionEngine
        self.transcriptionModel = transcriptionModel
        self.language = language
        self.device = device
        self.captureApp = captureApp
    }

    public var duration: TimeInterval { max(0, endedAt.timeIntervalSince(startedAt)) }

    /// Trimmed topic, or nil if blank.
    public var cleanTopic: String? {
        guard let t = topic?.trimmingCharacters(in: .whitespacesAndNewlines), !t.isEmpty else { return nil }
        return t
    }

    /// True when there is nothing worth saving.
    public var isEmpty: Bool {
        transcript.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && notes.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }
}
