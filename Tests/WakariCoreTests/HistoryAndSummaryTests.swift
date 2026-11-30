import Foundation
import Testing
@testable import WakariCore
@testable import WakariSummary

private let utc = TimeZone(identifier: "UTC")!
private let start = Date(timeIntervalSince1970: 1_796_040_666) // 2026-11-30T12:11:06Z

private func capture() -> Capture {
    Capture(
        source: .dictation,
        startedAt: start,
        endedAt: start.addingTimeInterval(95),
        topic: "Ideas: \"quoted\" & more",
        transcript: "First line of speech.",
        notes: "- point one\n- point two\n\n## Not a real section",
        transcriptionEngine: "whisperkit",
        transcriptionModel: "openai_whisper-base.en",
        language: "en",
        device: "mac",
        captureApp: "wakari-capture/0.2.0"
    )
}

@Test func roundTripsThroughMarkdown() throws {
    var c = capture()
    c.attachments = [CaptureAttachment(path: "x.assets/shot.png"), CaptureAttachment(path: "x.assets/spec.pdf")]
    c.summary = "Gist.\n\n**Key points**\n- one"
    c.summaryModel = "claude-opus-5-5"
    let md = MarkdownRenderer.render(c, timeZone: utc)
    #expect(md.contains("- ![shot.png](<x.assets/shot.png>)"))
    #expect(md.contains("- [spec.pdf](<x.assets/spec.pdf>)"))
    #expect(md.hasSuffix("## Summary\n\nGist.\n\n**Key points**\n- one\n"))

    let parsed = try #require(CaptureDocument.parse(md))
    #expect(parsed == c)
}

@Test func parsesVersionOneFilesWithoutNewFields() throws {
    let md = MarkdownRenderer.render(capture(), timeZone: utc)
    let parsed = try #require(CaptureDocument.parse(md))
    #expect(parsed.attachments.isEmpty)
    #expect(parsed.summary == nil)
    #expect(parsed.topic == "Ideas: \"quoted\" & more")
}

@Test func writesAttachmentsBesideTheMarkdown() throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent("wakari-test-\(UUID().uuidString)")
    defer { try? FileManager.default.removeItem(at: root) }
    let staging = root.appendingPathComponent("staging")
    try FileManager.default.createDirectory(at: staging, withIntermediateDirectories: true)
    let shot = staging.appendingPathComponent("Screen Shot 12.00.PNG")
    try Data([1, 2, 3]).write(to: shot)

    let inbox = root.appendingPathComponent("inbox")
    let url = try InboxWriter(folder: inbox).write(capture(), stagedAttachments: [shot], timeZone: utc)
    #expect(url.lastPathComponent == "2026-11-30-121106-dictation-ideas-quoted-more.md")
    let saved = try #require(try CaptureDocument.read(url))
    #expect(saved.attachments == [CaptureAttachment(path: "2026-11-30-121106-dictation-ideas-quoted-more.assets/screen-shot-12-00.png")])
    #expect(FileManager.default.fileExists(atPath: inbox.appendingPathComponent(saved.attachments[0].path).path))
    #expect(!FileManager.default.fileExists(atPath: shot.path))

    let entries = InboxReader.entries(in: inbox)
    #expect(entries.count == 1)
    #expect(entries[0].capture.id == saved.id)
}

@Test func claudeRequestAndResponse() throws {
    let body = ClaudeSummarizer.body(model: "claude-opus-5-5", capture: capture())
    #expect(body["model"] as? String == "claude-opus-5-5")
    #expect(body["fallbacks"] as? String == "default")
    #expect(body["temperature"] == nil)
    let message = try #require((body["messages"] as? [[String: Any]])?.first?["content"] as? String)
    #expect(message.contains("<transcript>\nFirst line of speech.\n</transcript>"))
    #expect(message.contains("Topic: Ideas"))

    let ok = #"{"content":[{"type":"thinking","thinking":""},{"type":"text","text":"  Gist.  "}],"stop_reason":"end_turn"}"#
    #expect(try ClaudeSummarizer.parse(Data(ok.utf8)) == "Gist.")

    let refused = #"{"content":[],"stop_reason":"refusal","stop_details":null}"#
    #expect(throws: SummaryError.self) { try ClaudeSummarizer.parse(Data(refused.utf8)) }
}

@Test func missingKeyFailsFast() async {
    await #expect(throws: SummaryError.self) {
        try await ClaudeSummarizer(apiKey: "").summarize(capture())
    }
}

@Test func editedTimestampRoundTrips() throws {
    var c = capture()
    c.editedAt = start.addingTimeInterval(3600)
    let md = MarkdownRenderer.render(c, timeZone: utc)
    #expect(md.contains("duration_seconds: 95\nedited: 2026-11-30T13:11:06Z\n"))
    #expect(try #require(CaptureDocument.parse(md)) == c)
}
