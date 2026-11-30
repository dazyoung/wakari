import Foundation

/// What the UI shows while someone is talking.
public struct TranscriptSnapshot: Sendable, Equatable {
    /// Text that won't change any more.
    public var confirmed: String
    /// Best guess for the last few seconds; may still be revised.
    public var pending: String
    /// 0…1 loudness of the most recent audio, for a level meter.
    public var level: Float
    /// Recent loudness values (oldest first, each 0…1), for a waveform.
    public var levels: [Float]

    public init(confirmed: String = "", pending: String = "", level: Float = 0, levels: [Float] = []) {
        self.confirmed = confirmed
        self.pending = pending
        self.level = level
        self.levels = levels
    }

    public var combined: String {
        [confirmed, pending].filter { !$0.isEmpty }.joined(separator: " ")
    }
}

public enum TranscriberStatus: Sendable, Equatable {
    case notLoaded
    case downloading(progress: Double)
    case loading
    case ready
    case failed(String)
}

/// Live speech-to-text from an audio source. The app talks only to this protocol so we can swap
/// engines (whisper.cpp, Apple SpeechAnalyzer) or sources (mic today; system/meeting audio later)
/// without touching the UI.
@MainActor
public protocol LiveTranscriber: AnyObject {
    var engineName: String { get }
    var modelName: String { get }
    var language: String? { get }
    var status: TranscriberStatus { get }

    /// Correctly spelled names and terms to prime recognition with (e.g. people from the knowledge
    /// graph). Takes effect from the next `start()`.
    var vocabulary: [String] { get set }

    /// Called on the main actor whenever `status` changes.
    var onStatusChange: ((TranscriberStatus) -> Void)? { get set }

    /// Download (if needed) and load the model. Safe to call repeatedly.
    func prepare() async throws

    /// Start capturing and transcribing. `onUpdate` is called on the main actor.
    func start(onUpdate: @escaping @MainActor (TranscriptSnapshot) -> Void) async throws

    /// Stop capturing, transcribe whatever is left, and return the final transcript.
    func stop() async throws -> String

    /// Free the model from memory (it will be reloaded by `prepare()`).
    func unload() async
}
