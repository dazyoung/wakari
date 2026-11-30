import AppKit

/// `WakariCapture --snapshot <folder>`: renders the main window's screens and the compact pill to PNGs
/// and quits. Used to check the UI (and make README images) without Screen Recording permission.
/// Combine with `-inbox.folder <path>` to show sample captures.
@MainActor
enum Snapshot {
    static var folder: URL? {
        let args = CommandLine.arguments
        guard let i = args.firstIndex(of: "--snapshot"), i + 1 < args.count else { return nil }
        return URL(fileURLWithPath: args[i + 1], isDirectory: true)
    }

    static func write(_ view: NSView, to url: URL, background: NSColor? = nil) {
        view.layoutSubtreeIfNeeded()
        guard let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return }
        view.cacheDisplay(in: view.bounds, to: rep)
        // cacheDisplay skips the window background, so composite onto it.
        let image = NSImage(size: view.bounds.size)
        image.lockFocus()
        view.effectiveAppearance.performAsCurrentDrawingAppearance {
            (background ?? NSColor.windowBackgroundColor).setFill()
            view.bounds.fill()
        }
        rep.draw(in: view.bounds, from: .zero, operation: .sourceOver, fraction: 1, respectFlipped: true, hints: nil)
        image.unlockFocus()
        guard let tiff = image.tiffRepresentation, let out = NSBitmapImageRep(data: tiff) else { return }
        try? out.representation(using: .png, properties: [:])?.write(to: url)
    }
}
