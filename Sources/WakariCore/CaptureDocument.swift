import Foundation

/// Reads inbox Markdown files back into `Capture` values.
///
/// This only understands the format `MarkdownRenderer` writes (front matter with flat keys, the
/// `transcription:` map and the `attachments:` list, then known `##` sections). It is not a general
/// YAML or Markdown parser.
public enum CaptureDocument {
    public static func parse(_ markdown: String) -> Capture? {
        let text = markdown.replacingOccurrences(of: "\r\n", with: "\n")
        guard text.hasPrefix("---\n") else { return nil }
        let afterOpen = text.index(text.startIndex, offsetBy: 4)
        guard let close = text.range(of: "\n---\n", range: afterOpen..<text.endIndex) else { return nil }
        let frontMatter = String(text[afterOpen..<close.lowerBound])
        let body = String(text[close.upperBound...])

        var fields: [String: String] = [:]
        var transcription: [String: String] = [:]
        var attachments: [CaptureAttachment] = []
        var currentMap: String?
        for line in frontMatter.split(separator: "\n", omittingEmptySubsequences: true).map(String.init) {
            if line.hasPrefix("  - "), currentMap == "attachments" {
                attachments.append(CaptureAttachment(path: unquote(String(line.dropFirst(4)))))
            } else if line.hasPrefix("  "), currentMap == "transcription", let (k, v) = keyValue(line.trimmingCharacters(in: .whitespaces)) {
                transcription[k] = unquote(v)
            } else if let (k, v) = keyValue(line) {
                if v.isEmpty {
                    currentMap = k
                } else {
                    currentMap = nil
                    fields[k] = unquote(v)
                }
            }
        }

        let iso = ISO8601DateFormatter()
        iso.formatOptions = [.withInternetDateTime]
        guard
            let startedString = fields["started"], let started = iso.date(from: startedString)
        else { return nil }
        let ended = fields["ended"].flatMap { iso.date(from: $0) } ?? started

        let sections = Self.sections(in: body)
        var transcript = sections["Transcript"] ?? ""
        if transcript == "_(no speech captured)_" { transcript = "" }

        return Capture(
            id: fields["id"].flatMap(UUID.init(uuidString:)) ?? UUID(),
            source: fields["source"].flatMap(CaptureSource.init(rawValue:)) ?? .dictation,
            startedAt: started,
            endedAt: ended,
            topic: fields["topic"],
            transcript: transcript,
            notes: sections["Notes"] ?? "",
            transcriptionEngine: transcription["engine"],
            transcriptionModel: transcription["model"],
            language: transcription["language"],
            device: fields["device"] ?? "",
            captureApp: fields["capture_app"] ?? "",
            attachments: attachments,
            summary: sections["Summary"],
            summaryModel: fields["summary_model"],
            editedAt: fields["edited"].flatMap { iso.date(from: $0) }
        )
    }

    public static func read(_ url: URL) throws -> Capture? {
        parse(try String(contentsOf: url, encoding: .utf8))
    }

    static let knownSections = ["Transcript", "Notes", "Attachments", "Summary"]

    /// Splits the body on the known `## ` headings, in the order they appear.
    static func sections(in body: String) -> [String: String] {
        var result: [String: String] = [:]
        var current: String?
        var buffer: [String] = []
        func flush() {
            if let current {
                result[current] = buffer.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
            }
            buffer = []
        }
        for line in body.components(separatedBy: "\n") {
            if line.hasPrefix("## "), case let name = String(line.dropFirst(3)).trimmingCharacters(in: .whitespaces),
               knownSections.contains(name), result[name] == nil, name != current {
                flush()
                current = name
            } else if current != nil {
                buffer.append(line)
            }
        }
        flush()
        return result
    }

    static func keyValue(_ line: String) -> (String, String)? {
        guard let colon = line.firstIndex(of: ":") else { return nil }
        let key = String(line[..<colon]).trimmingCharacters(in: .whitespaces)
        guard !key.isEmpty, !key.contains(" ") else { return nil }
        let value = String(line[line.index(after: colon)...]).trimmingCharacters(in: .whitespaces)
        return (key, value)
    }

    /// Reverses `MarkdownRenderer.yamlString`. Unquoted values are returned as-is.
    static func unquote(_ value: String) -> String {
        guard value.count >= 2, value.hasPrefix("\""), value.hasSuffix("\"") else { return value }
        let inner = value.dropFirst().dropLast()
        var out = ""
        var it = inner.makeIterator()
        while let c = it.next() {
            guard c == "\\" else { out.append(c); continue }
            switch it.next() {
            case "n": out.append("\n")
            case "r": out.append("\r")
            case "t": out.append("\t")
            case "\"": out.append("\"")
            case "\\": out.append("\\")
            case "x":
                var hex = ""
                if let a = it.next() { hex.append(a) }
                if let b = it.next() { hex.append(b) }
                if let v = UInt32(hex, radix: 16), let scalar = Unicode.Scalar(v) { out.unicodeScalars.append(scalar) }
            case let other?: out.append("\\"); out.append(other)
            case nil: out.append("\\")
            }
        }
        return out
    }
}

/// One file in the inbox, for the history list.
public struct InboxEntry: Identifiable, Sendable, Equatable {
    public var url: URL
    public var capture: Capture
    public var id: URL { url }
}

public enum InboxReader {
    /// All parseable captures in `folder`, newest first. Unreadable files are skipped.
    public static func entries(in folder: URL) -> [InboxEntry] {
        let fm = FileManager.default
        guard let urls = try? fm.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil, options: [.skipsHiddenFiles]) else {
            return []
        }
        return urls
            .filter { $0.pathExtension.lowercased() == "md" }
            .compactMap { url in (try? CaptureDocument.read(url)).flatMap { $0 }.map { InboxEntry(url: url, capture: $0) } }
            .sorted { $0.capture.startedAt > $1.capture.startedAt }
    }
}
