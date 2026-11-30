import Foundation

/// Renders a `Capture` as a Markdown file with YAML front matter.
///
/// The format is the contract with the future knowledge core (Postgres + pgvector ingester),
/// so it is versioned via `wakari_format`. Bump it if you change field meanings.
///
/// ```
/// ---
/// wakari_format: 1
/// id: 9F1C…
/// source: dictation
/// status: inbox
/// started: 2026-11-30T12:11:06+00:00
/// ended: 2026-11-30T12:13:40+00:00
/// duration_seconds: 154
/// topic: "Pricing idea"
/// transcription:
///   engine: whisperkit
///   model: openai_whisper-base.en
///   language: en
/// device: mac
/// capture_app: wakari-capture/0.1.0
/// ---
///
/// # Pricing idea
///
/// ## Transcript
/// …
///
/// ## Notes
/// …
///
/// ## Attachments        (only if any)
/// - ![screenshot-1.png](<2026-11-30-121106-dictation-pricing-idea.assets/screenshot-1.png>)
///
/// ## Summary            (only once generated)
/// …
/// ```
public enum MarkdownRenderer {
    public static let formatVersion = 1

    public static func render(_ capture: Capture, timeZone: TimeZone = .current) -> String {
        var fm: [String] = ["---"]
        fm.append("wakari_format: \(formatVersion)")
        fm.append("id: \(capture.id.uuidString.lowercased())")
        fm.append("source: \(capture.source.rawValue)")
        fm.append("status: inbox")
        fm.append("started: \(iso(capture.startedAt, timeZone))")
        fm.append("ended: \(iso(capture.endedAt, timeZone))")
        fm.append("duration_seconds: \(Int(capture.duration.rounded()))")
        if let edited = capture.editedAt {
            fm.append("edited: \(iso(edited, timeZone))")
        }
        if let topic = capture.cleanTopic {
            fm.append("topic: \(yamlString(topic))")
        }
        if capture.transcriptionEngine != nil || capture.transcriptionModel != nil || capture.language != nil {
            fm.append("transcription:")
            if let e = capture.transcriptionEngine { fm.append("  engine: \(yamlString(e))") }
            if let m = capture.transcriptionModel { fm.append("  model: \(yamlString(m))") }
            if let l = capture.language { fm.append("  language: \(yamlString(l))") }
        }
        fm.append("device: \(yamlString(capture.device))")
        fm.append("capture_app: \(yamlString(capture.captureApp))")
        if !capture.attachments.isEmpty {
            fm.append("attachments:")
            for a in capture.attachments { fm.append("  - \(yamlString(a.path))") }
        }
        if capture.summary != nil, let m = capture.summaryModel {
            fm.append("summary_model: \(yamlString(m))")
        }
        fm.append("---")

        var body: [String] = []
        body.append("# \(title(for: capture, timeZone: timeZone))")
        body.append("")
        body.append("## Transcript")
        body.append("")
        let transcript = capture.transcript.trimmingCharacters(in: .whitespacesAndNewlines)
        body.append(transcript.isEmpty ? "_(no speech captured)_" : transcript)
        let notes = capture.notes.trimmingCharacters(in: .whitespacesAndNewlines)
        if !notes.isEmpty {
            body.append("")
            body.append("## Notes")
            body.append("")
            body.append(notes)
        }
        if !capture.attachments.isEmpty {
            body.append("")
            body.append("## Attachments")
            body.append("")
            for a in capture.attachments {
                let link = "[\(escapeLinkText(a.fileName))](<\(a.path)>)"
                body.append(a.isImage ? "- !\(link)" : "- \(link)")
            }
        }
        if let summary = capture.summary?.trimmingCharacters(in: .whitespacesAndNewlines), !summary.isEmpty {
            body.append("")
            body.append("## Summary")
            body.append("")
            body.append(summary)
        }

        return fm.joined(separator: "\n") + "\n\n" + body.joined(separator: "\n") + "\n"
    }

    /// Heading: the topic if given, otherwise "Dictation – 30 Nov 2026, 12:11".
    public static func title(for capture: Capture, timeZone: TimeZone = .current) -> String {
        if let topic = capture.cleanTopic { return topic }
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_GB")
        f.timeZone = timeZone
        f.dateFormat = "d MMM yyyy, HH:mm"
        let kind: String
        switch capture.source {
        case .dictation: kind = "Dictation"
        case .meeting: kind = "Meeting"
        case .note: kind = "Note"
        }
        return "\(kind) – \(f.string(from: capture.startedAt))"
    }

    static func iso(_ date: Date, _ tz: TimeZone) -> String {
        let f = ISO8601DateFormatter()
        f.timeZone = tz
        f.formatOptions = [.withInternetDateTime]
        return f.string(from: date)
    }

    static func escapeLinkText(_ s: String) -> String {
        s.replacingOccurrences(of: "[", with: "\\[").replacingOccurrences(of: "]", with: "\\]")
    }

    /// Always double-quote and escape, so topics like `yes`, `12:30` or `- foo` stay strings.
    static func yamlString(_ s: String) -> String {
        var out = "\""
        for ch in s.unicodeScalars {
            switch ch {
            case "\\": out += "\\\\"
            case "\"": out += "\\\""
            case "\n": out += "\\n"
            case "\r": out += "\\r"
            case "\t": out += "\\t"
            default:
                if ch.value < 0x20 {
                    out += String(format: "\\x%02X", ch.value)
                } else {
                    out.unicodeScalars.append(ch)
                }
            }
        }
        return out + "\""
    }
}
