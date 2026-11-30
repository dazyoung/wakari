import Foundation
import WakariCore

/// Summaries from a local [Ollama](https://ollama.com) server, so nothing leaves your machine.
public struct OllamaSummarizer: Summarizer {
    public static let defaultURL = URL(string: "http://localhost:11434")!
    public static let defaultModel = "llama3.2"

    public var baseURL: URL
    public var model: String
    public var session: URLSession

    public init(baseURL: URL = OllamaSummarizer.defaultURL, model: String = OllamaSummarizer.defaultModel, session: URLSession = .shared) {
        self.baseURL = baseURL
        self.model = model
        self.session = session
    }

    public var modelLabel: String { "ollama/\(model)" }

    public func summarize(_ capture: Capture) async throws -> String {
        guard SummaryPrompt.hasContent(capture) else { throw SummaryError.emptyTranscript }

        var request = URLRequest(url: baseURL.appendingPathComponent("api/chat"), timeoutInterval: 300)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "content-type")
        let body: [String: Any] = [
            "model": model,
            "stream": false,
            "messages": [
                ["role": "system", "content": SummaryPrompt.system],
                ["role": "user", "content": SummaryPrompt.userMessage(for: capture)],
            ],
        ]
        request.httpBody = try JSONSerialization.data(withJSONObject: body)

        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request)
        } catch {
            throw SummaryError.badResponse("couldn't reach Ollama at \(baseURL.absoluteString). Is it running?")
        }
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        guard (200..<300).contains(status) else {
            throw SummaryError.badResponse(json?["error"] as? String ?? "HTTP \(status)")
        }
        let text = ((json?["message"] as? [String: Any])?["content"] as? String ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { throw SummaryError.badResponse("empty summary") }
        return text
    }
}
