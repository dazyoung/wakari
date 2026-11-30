import Foundation
import Testing
@testable import WakariCore

private let utc = TimeZone(identifier: "UTC")!
private let start = Date(timeIntervalSince1970: 1_796_040_666) // 2026-11-30T12:11:06Z

private func sample(topic: String? = "Pricing idea", notes: String = "- follow up with Sam") -> Capture {
    Capture(
        id: UUID(uuidString: "9F1C0000-0000-0000-0000-000000000001")!,
        source: .dictation,
        startedAt: start,
        endedAt: start.addingTimeInterval(154.4),
        topic: topic,
        transcript: "  We should try usage based pricing.  ",
        notes: notes,
        transcriptionEngine: "whisperkit",
        transcriptionModel: "openai_whisper-base.en",
        language: "en",
        device: "mac",
        captureApp: "wakari-capture/0.1.0"
    )
}

@Test func rendersFrontMatterAndBody() {
    let md = MarkdownRenderer.render(sample(), timeZone: utc)
    #expect(md.hasPrefix("---\nwakari_format: 1\nid: 9f1c0000-0000-0000-0000-000000000001\nsource: dictation\nstatus: inbox\n"))
    #expect(md.contains("started: 2026-11-30T12:11:06Z\n"))
    #expect(md.contains("ended: 2026-11-30T12:13:40Z\n"))
    #expect(md.contains("duration_seconds: 154\n"))
    #expect(md.contains("topic: \"Pricing idea\"\n"))
    #expect(md.contains("transcription:\n  engine: \"whisperkit\"\n  model: \"openai_whisper-base.en\"\n  language: \"en\"\n"))
    #expect(md.contains("\n# Pricing idea\n\n## Transcript\n\nWe should try usage based pricing.\n\n## Notes\n\n- follow up with Sam\n"))
}

@Test func omitsEmptyTopicAndNotes() {
    let md = MarkdownRenderer.render(sample(topic: "   ", notes: " \n"), timeZone: utc)
    #expect(!md.contains("topic:"))
    #expect(!md.contains("## Notes"))
    #expect(md.contains("# Dictation – 30 Nov 2026, 12:11"))
}

@Test func escapesYamlStrings() {
    #expect(MarkdownRenderer.yamlString("yes") == "\"yes\"")
    #expect(MarkdownRenderer.yamlString("say \"hi\"\\now\n") == "\"say \\\"hi\\\"\\\\now\\n\"")
}

@Test func slugs() {
    #expect(Slug.make("Café: Pricing / Idea #2!") == "cafe-pricing-idea-2")
    #expect(Slug.make("   ") == "")
    #expect(Slug.make("abc def ghi", maxLength: 5) == "abc-d")
    #expect(Slug.make("abc def", maxLength: 4) == "abc")
}

@Test func writesUniqueFiles() throws {
    let dir = FileManager.default.temporaryDirectory.appendingPathComponent("wakari-test-\(UUID().uuidString)")
    defer { try? FileManager.default.removeItem(at: dir) }
    let writer = InboxWriter(folder: dir)
    let a = try writer.write(sample(), timeZone: utc)
    let b = try writer.write(sample(), timeZone: utc)
    #expect(a.lastPathComponent == "2026-11-30-121106-dictation-pricing-idea.md")
    #expect(b.lastPathComponent == "2026-11-30-121106-dictation-pricing-idea-2.md")
    let text = try String(contentsOf: a, encoding: .utf8)
    #expect(text.contains("We should try usage based pricing."))
}
