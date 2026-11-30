import Combine
import Foundation
import SwiftUI

/// Where the main window is pointing.
public enum Route: Hashable {
    /// The live capture screen.
    case now
    /// A saved capture, by file URL.
    case entry(URL)
    case settings
}

/// UI state for the shared views. Kept in an ObservableObject the shell owns (rather than `@State`)
/// so the shell can navigate too, e.g. "Show History" from the menu bar.
@MainActor
public final class AppViewState: ObservableObject {
    @Published public var route: Route? = .now
    @Published public var search = ""
    /// The current dictation shortcut, e.g. "⌃⌥D".
    @Published public var hotkeyLabel: String
    @Published var isDropTargeted = false

    /// The capture being edited, and the edited text (only while editing).
    @Published public var editingURL: URL?
    @Published public var editTopic = ""
    @Published public var editTranscript = ""
    @Published public var editNotes = ""

    public init(hotkeyLabel: String) {
        self.hotkeyLabel = hotkeyLabel
    }
}

/// What the platform shell provides to the shared views: things SwiftUI can't do portably.
public struct CaptureShell {
    /// Shown in the sidebar footer, e.g. "0.4.0".
    public var appVersion: String
    public var reveal: (URL) -> Void
    public var open: (URL) -> Void
    /// Pick files to attach. nil hides the button.
    public var addFiles: (() -> Void)?
    /// Take a screenshot and attach it. nil hides the button.
    public var takeScreenshot: (() -> Void)?
    /// Attach an image or file from the clipboard. nil hides the button.
    public var pasteImage: (() -> Void)?
    /// The settings screen, which needs platform pieces (folder picker, shortcut recorder).
    public var settingsView: () -> AnyView

    public init(appVersion: String, reveal: @escaping (URL) -> Void, open: @escaping (URL) -> Void,
                addFiles: (() -> Void)? = nil, takeScreenshot: (() -> Void)? = nil, pasteImage: (() -> Void)? = nil,
                settingsView: @escaping () -> AnyView) {
        self.appVersion = appVersion
        self.reveal = reveal
        self.open = open
        self.addFiles = addFiles
        self.takeScreenshot = takeScreenshot
        self.pasteImage = pasteImage
        self.settingsView = settingsView
    }
}
