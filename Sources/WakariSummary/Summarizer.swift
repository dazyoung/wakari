import Foundation
import WakariCore

/// Turns a capture into a short Markdown summary. One implementation per model provider,
/// so the app can switch between a hosted model (Claude) and a local one (Ollama).
public protocol Summarizer: Sendable {
    /// Stored in the file's `summary_model` field, e.g. "claude-opus-5-5" or "ollama/llama3.2".
    var modelLabel: String { get }
    func summarize(_ capture: Capture) async throws -> String
}

public enum SummaryProvider: String, CaseIterable, Codable, Sendable, Identifiable {
    case off
    case claude
    case ollama

    public var id: String { rawValue }

    public var label: String {
        switch self {
        case .off: "Off"
        case .claude: "Claude (Anthropic API)"
        case .ollama: "Ollama (local)"
        }
    }

    /// True when the transcript is sent off this device.
    public var isRemote: Bool { self == .claude }
}

public enum SummaryError: LocalizedError {
    case missingAPIKey
    case badResponse(String)
    case refused
    case emptyTranscript

    public var errorDescription: String? {
        switch self {
        case .missingAPIKey: "Add an Anthropic API key in Settings to generate summaries."
        case .badResponse(let detail): "The summary request failed: \(detail)"
        case .refused: "The model declined to summarize this capture."
        case .emptyTranscript: "There's nothing to summarize yet."
        }
    }
}

/// The prompt shared by every provider, so summaries look the same whichever model wrote them.
public enum SummaryPrompt {
    public static let system = """
    You summarize short voice notes that someone dictated into their personal knowledge base. \
    Write in the same language as the transcript. Be faithful to what was said: don't add facts, \
    advice or opinions. The transcript comes from speech recognition, so silently fix obvious \
    mis-hearings where the meaning is clear.

    Reply with Markdown only, in this shape, and nothing before or after it:
    One or two sentences giving the gist.

    **Key points**
    - up to 6 short bullets

    **Actions**
    - any to-dos, follow-ups or decisions, each starting with a verb

    Leave out the Actions heading entirely if there are none. For a very short note, the gist alone is enough.
    """

    public static func userMessage(for capture: Capture) -> String {
        var parts: [String] = []
        if let topic = capture.cleanTopic { parts.append("Topic: \(topic)") }
        let minutes = Int((capture.duration / 60).rounded())
        parts.append("Length: about \(max(minutes, 1)) minute\(minutes == 1 ? "" : "s")")
        parts.append("<transcript>\n\(capture.transcript.trimmingCharacters(in: .whitespacesAndNewlines))\n</transcript>")
        let notes = capture.notes.trimmingCharacters(in: .whitespacesAndNewlines)
        if !notes.isEmpty { parts.append("<typed_notes>\n\(notes)\n</typed_notes>") }
        if !capture.attachments.isEmpty {
            parts.append("Attached files: " + capture.attachments.map(\.fileName).joined(separator: ", "))
        }
        return parts.joined(separator: "\n\n")
    }

    static func hasContent(_ capture: Capture) -> Bool {
        !capture.transcript.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            || !capture.notes.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }
}
