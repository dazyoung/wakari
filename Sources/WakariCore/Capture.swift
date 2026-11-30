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
    /// Files and screenshots added during the capture, stored next to the Markdown file.
    public var attachments: [CaptureAttachment]
    /// Generated summary (Markdown), shown at the end of the file.
    public var summary: String?
    /// Which model wrote `summary`, e.g. "claude-opus-5-5" or "ollama/llama3.2".
    public var summaryModel: String?
    /// When the capture was last edited by hand, if ever.
    public var editedAt: Date?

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
        captureApp: String,
        attachments: [CaptureAttachment] = [],
        summary: String? = nil,
        summaryModel: String? = nil,
        editedAt: Date? = nil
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
        self.attachments = attachments
        self.summary = summary
        self.summaryModel = summaryModel
        self.editedAt = editedAt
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
            && attachments.isEmpty
    }
}

/// A file kept alongside a capture. `path` is relative to the folder holding the Markdown file,
/// e.g. `2026-11-30-121106-dictation.assets/screenshot-1.png`.
public struct CaptureAttachment: Codable, Sendable, Equatable, Hashable {
    public var path: String

    public init(path: String) {
        self.path = path
    }

    public var fileName: String { (path as NSString).lastPathComponent }

    public var isImage: Bool {
        ["png", "jpg", "jpeg", "gif", "heic", "webp", "tiff", "bmp"]
            .contains((path as NSString).pathExtension.lowercased())
    }
}
