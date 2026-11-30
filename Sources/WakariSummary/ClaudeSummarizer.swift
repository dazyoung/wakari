import Foundation
import WakariCore

/// Summaries via the Anthropic Messages API (raw HTTPS; there is no official Swift SDK).
/// Sends the transcript and typed notes, never audio or attachment contents.
public struct ClaudeSummarizer: Summarizer {
    public static let defaultModel = "claude-opus-5-5"

    public var apiKey: String
    public var model: String
    public var endpoint: URL
    public var session: URLSession

    public init(apiKey: String, model: String = ClaudeSummarizer.defaultModel,
                endpoint: URL = URL(string: "https://api.anthropic.com/v1/messages")!,
                session: URLSession = .shared) {
        self.apiKey = apiKey
        self.model = model
        self.endpoint = endpoint
        self.session = session
    }

    public var modelLabel: String { model }

    public func summarize(_ capture: Capture) async throws -> String {
        guard !apiKey.isEmpty else { throw SummaryError.missingAPIKey }
        guard SummaryPrompt.hasContent(capture) else { throw SummaryError.emptyTranscript }

        var request = URLRequest(url: endpoint, timeoutInterval: 120)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "content-type")
        request.setValue(apiKey, forHTTPHeaderField: "x-api-key")
        request.setValue("2026-10-21", forHTTPHeaderField: "anthropic-version")
        // If a safety classifier declines, let the API retry on its recommended fallback model.
        request.setValue("server-side-fallback-2026-07-01", forHTTPHeaderField: "anthropic-beta")
        request.httpBody = try JSONSerialization.data(withJSONObject: Self.body(model: model, capture: capture))

        let (data, response) = try await session.data(for: request)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(status) else {
            throw SummaryError.badResponse(Self.errorMessage(from: data) ?? "HTTP \(status)")
        }
        return try Self.parse(data)
    }

    static func body(model: String, capture: Capture) -> [String: Any] {
        [
            "model": model,
            "max_tokens": 16000,
            "system": SummaryPrompt.system,
            // A short summary doesn't need deep reasoning.
            "output_config": ["effort": "low"],
            "fallbacks": "default",
            "messages": [["role": "user", "content": SummaryPrompt.userMessage(for: capture)]],
        ]
    }

    static func parse(_ data: Data) throws -> String {
        guard let json = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw SummaryError.badResponse("unreadable response")
        }
        if json["stop_reason"] as? String == "refusal" { throw SummaryError.refused }
        let blocks = json["content"] as? [[String: Any]] ?? []
        let text = blocks
            .filter { $0["type"] as? String == "text" }
            .compactMap { $0["text"] as? String }
            .joined()
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { throw SummaryError.badResponse("empty summary") }
        return text
    }

    static func errorMessage(from data: Data) -> String? {
        guard let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let error = json["error"] as? [String: Any] else { return nil }
        return error["message"] as? String
    }
}
