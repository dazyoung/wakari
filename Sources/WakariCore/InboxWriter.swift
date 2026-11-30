import Foundation

/// Writes captures into the inbox folder as one Markdown file each.
///
/// The inbox is a plain folder: the future knowledge core watches/ingests it and moves or marks
/// files once processed. Wakari Capture only adds files here, and only edits its own files (to add a generated summary).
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
    ///
    /// `stagedAttachments` are moved (not copied) into a `<name>.assets` folder beside the Markdown
    /// file and listed in the capture. Anything already in `capture.attachments` is kept as-is.
    @discardableResult
    public func write(_ capture: Capture, stagedAttachments: [URL] = [], timeZone: TimeZone = .current) throws -> URL {
        let fm = FileManager.default
        try fm.createDirectory(at: folder, withIntermediateDirectories: true)

        let base = Self.fileBaseName(for: capture, timeZone: timeZone)
        var name = base
        var n = 2
        while fm.fileExists(atPath: folder.appendingPathComponent(name + ".md").path)
                || fm.fileExists(atPath: folder.appendingPathComponent(name + ".assets").path) {
            name = "\(base)-\(n)"
            n += 1
        }
        let url = folder.appendingPathComponent(name).appendingPathExtension("md")

        var capture = capture
        if !stagedAttachments.isEmpty {
            let assetsName = name + ".assets"
            let assets = folder.appendingPathComponent(assetsName, isDirectory: true)
            try fm.createDirectory(at: assets, withIntermediateDirectories: true)
            for source in stagedAttachments {
                let fileName = Self.uniqueFileName(Self.safeFileName(source.lastPathComponent), in: assets)
                try fm.moveItem(at: source, to: assets.appendingPathComponent(fileName))
                capture.attachments.append(CaptureAttachment(path: "\(assetsName)/\(fileName)"))
            }
        }

        try Data(MarkdownRenderer.render(capture, timeZone: timeZone).utf8).write(to: url, options: [.atomic])
        return url
    }

    /// Rewrites an existing capture file in place (e.g. to add a summary).
    public static func update(_ capture: Capture, at url: URL, timeZone: TimeZone = .current) throws {
        try Data(MarkdownRenderer.render(capture, timeZone: timeZone).utf8).write(to: url, options: [.atomic])
    }

    /// Keeps the extension, slugs the rest: "Screen Shot 2026-11-30 at 12.00.png" -> "screen-shot-2026-11-30-at-12-00.png".
    public static func safeFileName(_ name: String) -> String {
        let ext = (name as NSString).pathExtension.lowercased()
        var stem = Slug.make((name as NSString).deletingPathExtension, maxLength: 60)
        if stem.isEmpty { stem = "file" }
        let safeExt = Slug.make(ext, maxLength: 10)
        return safeExt.isEmpty ? stem : "\(stem).\(safeExt)"
    }

    static func uniqueFileName(_ name: String, in folder: URL) -> String {
        let fm = FileManager.default
        guard fm.fileExists(atPath: folder.appendingPathComponent(name).path) else { return name }
        let ext = (name as NSString).pathExtension
        let stem = (name as NSString).deletingPathExtension
        var n = 2
        while true {
            let candidate = ext.isEmpty ? "\(stem)-\(n)" : "\(stem)-\(n).\(ext)"
            if !fm.fileExists(atPath: folder.appendingPathComponent(candidate).path) { return candidate }
            n += 1
        }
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
