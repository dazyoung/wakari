import Foundation

/// Writes captures into the inbox folder as one Markdown file each.
///
/// The inbox is a plain folder: the future knowledge core watches/ingests it and moves or marks
/// files once processed. Wakari Capture only ever *adds* files here; it never edits or deletes.
public struct InboxWriter: Sendable {
    public var folder: URL

    public init(folder: URL) {
        self.folder = folder
    }

    /// Default inbox: `~/Wakari/Inbox`. (Guess: visible in Finder, easy to sync or point an ingester at.)
    public static var defaultFolder: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Wakari", isDirectory: true)
            .appendingPathComponent("Inbox", isDirectory: true)
    }

    /// Writes the capture atomically and returns the file URL.
    @discardableResult
    public func write(_ capture: Capture, timeZone: TimeZone = .current) throws -> URL {
        let fm = FileManager.default
        try fm.createDirectory(at: folder, withIntermediateDirectories: true)

        let base = Self.fileBaseName(for: capture, timeZone: timeZone)
        var url = folder.appendingPathComponent(base).appendingPathExtension("md")
        var n = 2
        while fm.fileExists(atPath: url.path) {
            url = folder.appendingPathComponent("\(base)-\(n)").appendingPathExtension("md")
            n += 1
        }

        let markdown = MarkdownRenderer.render(capture, timeZone: timeZone)
        try Data(markdown.utf8).write(to: url, options: [.atomic])
        return url
    }

    /// `2026-11-30-121106-dictation-pricing-idea` – sorts chronologically in any file browser.
    public static func fileBaseName(for capture: Capture, timeZone: TimeZone = .current) -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = timeZone
        f.dateFormat = "yyyy-MM-dd-HHmmss"
        var name = "\(f.string(from: capture.startedAt))-\(capture.source.rawValue)"
        if let topic = capture.cleanTopic {
            let slug = Slug.make(topic, maxLength: 48)
            if !slug.isEmpty { name += "-\(slug)" }
        }
        return name
    }
}

public enum Slug {
    /// Lowercase ASCII, words joined by `-`. Diacritics folded ("Café" -> "cafe").
    public static func make(_ s: String, maxLength: Int = 60) -> String {
        let folded = s.folding(options: [.diacriticInsensitive, .caseInsensitive, .widthInsensitive], locale: Locale(identifier: "en_US_POSIX"))
            .lowercased()
        var out = ""
        var lastWasDash = false
        for scalar in folded.unicodeScalars {
            if scalar.isASCII, CharacterSet.alphanumerics.contains(scalar) {
                out.unicodeScalars.append(scalar)
                lastWasDash = false
            } else if !lastWasDash, !out.isEmpty {
                out.append("-")
                lastWasDash = true
            }
        }
        while out.hasSuffix("-") { out.removeLast() }
        if out.count > maxLength {
            out = String(out.prefix(maxLength))
            while out.hasSuffix("-") { out.removeLast() }
        }
        return out
    }
}
