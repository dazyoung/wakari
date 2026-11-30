import AppKit
import Combine
import SwiftUI
import WakariCaptureUI

let appVersion = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "dev"

@main
@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    static func main() {
        if FileCommand.runIfRequested() {
            RunLoop.main.run()
            return
        }
        let app = NSApplication.shared
        let delegate = AppDelegate()
        app.delegate = delegate
        app.setActivationPolicy(.accessory) // menu bar only, no Dock icon
        app.run()
    }

    private let settings = CaptureSettings()
    private lazy var model = CaptureModel(settings: settings, device: "mac", captureApp: "wakari-capture/\(appVersion)")
    private let shortcut = ShortcutSettings()
    private var combo: HotKey.Combo { shortcut.combo }
    private var statusItem: NSStatusItem!
    private var window: NSWindow!
    private var pill: NSPanel!
    private var hotKey: HotKey?
    private var cancellables: Set<AnyCancellable> = []
    private lazy var viewState = AppViewState(hotkeyLabel: shortcut.combo.label)
    private var pillHideTask: Task<Void, Never>?

    func applicationDidFinishLaunching(_ notification: Notification) {
        setUpStatusItem()
        setUpWindow()
        setUpPill()

        shortcut.apply = { [weak self] combo in self?.registerHotKey(combo) ?? false }
        shortcut.suspend = { [weak self] suspended in
            guard let self else { return }
            if suspended { self.hotKey = nil } else { _ = self.registerHotKey(self.shortcut.combo) }
        }
        if !registerHotKey(combo) {
            model.errorMessage = "Couldn't register \(combo.label); another app may be using it. Pick another shortcut in Settings."
        }

        model.$phase
            .receive(on: RunLoop.main)
            .sink { [weak self] phase in
                self?.updateIcon(phase)
                self?.phaseChanged(phase)
            }
            .store(in: &cancellables)

        if let folder = Snapshot.folder {
            runSnapshots(into: folder)
            return
        }
        model.warmUp()
        model.refreshHistory()
        model.refreshKnowledge()
        // Keep topics and names reasonably fresh without polling hard.
        Timer.scheduledTimer(withTimeInterval: 10 * 60, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.model.refreshKnowledge() }
        }
    }

    private func runSnapshots(into folder: URL) {
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        model.refreshHistory()
        showWindow(route: .now)
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 1_500_000_000)
            Snapshot.write(window.contentView!, to: folder.appendingPathComponent("now.png"))
            if let first = model.history.first {
                viewState.route = .entry(first.url)
                try? await Task.sleep(nanoseconds: 800_000_000)
                Snapshot.write(window.contentView!, to: folder.appendingPathComponent("entry.png"))
                viewState.editTopic = first.capture.cleanTopic ?? ""
                viewState.editTranscript = first.capture.transcript
                viewState.editNotes = first.capture.notes
                viewState.editingURL = first.url
                try? await Task.sleep(nanoseconds: 800_000_000)
                Snapshot.write(window.contentView!, to: folder.appendingPathComponent("edit.png"))
                viewState.editingURL = nil
            }
            viewState.route = .settings
            try? await Task.sleep(nanoseconds: 800_000_000)
            Snapshot.write(window.contentView!, to: folder.appendingPathComponent("settings.png"))
            window.orderOut(nil)
            pill.orderFrontRegardless()
            try? await Task.sleep(nanoseconds: 600_000_000)
            Snapshot.write(pill.contentView!, to: folder.appendingPathComponent("pill.png"), background: .systemGray)
            NSApp.terminate(nil)
        }
    }

    /// Clicking the Dock icon (shown while the window is open) brings the window back.
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showWindow(route: nil)
        return true
    }

    // MARK: Status item

    private func setUpStatusItem() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        statusItem.button?.target = self
        statusItem.button?.action = #selector(statusItemClicked(_:))
        statusItem.button?.sendAction(on: [.leftMouseUp, .rightMouseUp])
        updateIcon(.idle)
    }

    private func updateIcon(_ phase: CaptureModel.Phase) {
        let name: String
        switch phase {
        case .recording: name = "record.circle.fill"
        case .starting, .finishing: name = "ellipsis.circle"
        case .idle: name = "waveform.circle"
        }
        let image = NSImage(systemSymbolName: name, accessibilityDescription: "Wakari Capture")
        image?.isTemplate = phase != .recording
        statusItem.button?.image = image
        statusItem.button?.contentTintColor = phase == .recording ? .systemRed : nil
    }

    @objc private func statusItemClicked(_ sender: NSStatusBarButton) {
        if NSApp.currentEvent?.type == .rightMouseUp {
            showMenu()
        } else if window.isVisible && NSApp.isActive {
            window.orderOut(nil)
            windowDidHide()
        } else {
            showWindow(route: nil)
        }
    }

    private func showMenu() {
        let menu = NSMenu()
        let about = NSMenuItem(title: "Wakari Capture \(appVersion)", action: nil, keyEquivalent: "")
        about.isEnabled = false
        menu.addItem(about)
        menu.addItem(.separator())
        let toggle = NSMenuItem(title: model.isRecording ? "Stop Dictation" : "Start Dictation", action: #selector(menuToggle), keyEquivalent: "")
        toggle.target = self
        menu.addItem(toggle)
        let open = NSMenuItem(title: "Open Wakari", action: #selector(openWindow), keyEquivalent: "")
        open.target = self
        menu.addItem(open)
        let inbox = NSMenuItem(title: "Open Inbox Folder", action: #selector(openInbox), keyEquivalent: "")
        inbox.target = self
        menu.addItem(inbox)
        menu.addItem(.separator())
        let prefs = NSMenuItem(title: "Settings…", action: #selector(openSettings), keyEquivalent: ",")
        prefs.target = self
        menu.addItem(prefs)
        menu.addItem(.separator())
        menu.addItem(NSMenuItem(title: "Quit Wakari Capture", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q"))
        statusItem.menu = menu
        statusItem.button?.performClick(nil)
        statusItem.menu = nil
    }

    @objc private func menuToggle() { hotKeyPressed() }
    @objc private func openWindow() { showWindow(route: nil) }
    @objc private func openSettings() { showWindow(route: .settings) }

    /// Replaces the global shortcut. Returns false if it couldn't be registered.
    private func registerHotKey(_ combo: HotKey.Combo) -> Bool {
        hotKey = nil // unregister the old one first
        guard let key = HotKey(combo, action: { [weak self] in self?.hotKeyPressed() }) else { return false }
        hotKey = key
        viewState.hotkeyLabel = combo.label
        return true
    }

    @objc private func openInbox() {
        let folder = settings.inboxFolder
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        NSWorkspace.shared.open(folder)
    }

    // MARK: Main window

    private func setUpWindow() {
        window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1000, height: 660),
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: true
        )
        window.title = "Wakari"
        window.titleVisibility = .hidden
        window.titlebarAppearsTransparent = true
        window.isReleasedWhenClosed = false
        window.minSize = NSSize(width: 780, height: 520)
        window.delegate = self
        window.collectionBehavior = [.fullScreenPrimary]
        // An empty unified toolbar gives the modern tall title bar with the sidebar toggle.
        let toolbar = NSToolbar(identifier: "WakariMain")
        toolbar.displayMode = .iconOnly
        window.toolbar = toolbar
        window.toolbarStyle = .unified

        let shell = CaptureShell(
            appVersion: appVersion,
            reveal: { NSWorkspace.shared.activateFileViewerSelecting([$0]) },
            open: { NSWorkspace.shared.open($0) },
            addFiles: { [weak self] in self?.chooseFiles() },
            takeScreenshot: { [weak self] in self?.takeScreenshot() },
            pasteImage: { [weak self] in self?.pasteFromClipboard() },
            settingsView: { [unowned self] in
                AnyView(SettingsView(
                    settings: self.settings,
                    model: self.model,
                    shortcut: self.shortcut,
                    onChange: { [weak self] in self?.model.applySettings() }
                ))
            }
        )
        window.contentView = NSHostingView(rootView: AppShellView(model: model, state: viewState, shell: shell))
        window.setFrameAutosaveName("WakariMainWindow")
        if !window.setFrameUsingName("WakariMainWindow") { window.center() }
    }

    /// Shows the main window. The app gets a Dock icon while the window is open, like any other app.
    private func showWindow(route: Route?) {
        if let route { viewState.route = route }
        hidePill()
        model.refreshKnowledge()
        NSApp.setActivationPolicy(.regular)
        NSApp.activate(ignoringOtherApps: true)
        window.makeKeyAndOrderFront(nil)
    }

    func windowWillClose(_ notification: Notification) {
        guard (notification.object as? NSWindow) === window else { return }
        windowDidHide()
    }

    private func windowDidHide() {
        NSApp.setActivationPolicy(.accessory)
        if model.isRecording { showPill() }
    }

    private var windowIsInFront: Bool { window.isVisible && NSApp.isActive && !window.isMiniaturized }

    private func hotKeyPressed() {
        if windowIsInFront {
            if model.phase == .idle { viewState.route = .now }
        } else if model.phase == .idle {
            showPill()
        }
        model.toggle()
    }

    // MARK: Compact pill

    private func setUpPill() {
        pill = NSPanel(
            contentRect: NSRect(x: 0, y: 0, width: 460, height: 76),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: true
        )
        pill.isFloatingPanel = true
        pill.level = .statusBar
        pill.backgroundColor = .clear
        pill.isOpaque = false
        pill.hasShadow = false // the SwiftUI view draws its own
        pill.hidesOnDeactivate = false
        pill.isMovableByWindowBackground = true
        pill.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
        let view = CompactPillView(model: model, state: viewState) { [weak self] in
            self?.showWindow(route: .now)
        }
        pill.contentView = NSHostingView(rootView: view)
        pill.setFrameAutosaveName("WakariPill")
        if !pill.setFrameUsingName("WakariPill"), let screen = NSScreen.main {
            let f = screen.visibleFrame
            pill.setFrameOrigin(NSPoint(x: f.midX - pill.frame.width / 2, y: f.maxY - pill.frame.height - 8))
        }
    }

    private func showPill() {
        pillHideTask?.cancel()
        guard !windowIsInFront else { return }
        pill.alphaValue = 0
        pill.orderFrontRegardless()
        NSAnimationContext.runAnimationGroup { $0.duration = 0.18; pill.animator().alphaValue = 1 }
    }

    private func hidePill() {
        pillHideTask?.cancel()
        guard pill.isVisible else { return }
        NSAnimationContext.runAnimationGroup({ $0.duration = 0.18; pill.animator().alphaValue = 0 }) { [weak self] in
            Task { @MainActor in self?.pill.orderOut(nil) }
        }
    }

    /// After a capture is saved from the pill, show "Saved" for a moment, then tuck it away.
    private func phaseChanged(_ phase: CaptureModel.Phase) {
        guard phase == .idle, pill.isVisible else { return }
        pillHideTask?.cancel()
        pillHideTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 1_600_000_000)
            guard !Task.isCancelled, let self, self.model.phase == .idle else { return }
            self.hidePill()
        }
    }

    // MARK: Attachments

    private func chooseFiles() {
        let open = NSOpenPanel()
        open.allowsMultipleSelection = true
        open.canChooseDirectories = false
        open.prompt = "Attach"
        NSApp.activate(ignoringOtherApps: true)
        guard open.runModal() == .OK else { return }
        open.urls.forEach { model.addAttachment(copying: $0) }
    }

    /// Hides the panel, lets you drag out an area (or press Space for a window), then attaches it.
    /// macOS asks for Screen Recording permission the first time.
    private func takeScreenshot() {
        let windowWasVisible = window.isVisible
        let pillWasVisible = pill.isVisible
        window.orderOut(nil)
        pill.orderOut(nil)
        let formatter = DateFormatter()
        formatter.dateFormat = "yyyy-MM-dd-HHmmss"
        let file = FileManager.default.temporaryDirectory
            .appendingPathComponent("screenshot-\(formatter.string(from: Date())).png")
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
        process.arguments = ["-i", "-x", file.path]
        process.terminationHandler = { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                if windowWasVisible { self.window.makeKeyAndOrderFront(nil) }
                if pillWasVisible { self.pill.orderFrontRegardless() }
                if FileManager.default.fileExists(atPath: file.path) {
                    self.model.addAttachment(moving: file)
                }
            }
        }
        do {
            try process.run()
        } catch {
            if windowWasVisible { window.makeKeyAndOrderFront(nil) }
            if pillWasVisible { pill.orderFrontRegardless() }
            model.errorMessage = "Couldn't start a screenshot: \(error.localizedDescription)"
        }
    }

    /// Attaches copied files, or a copied image (e.g. from ⌃⇧⌘4) as a PNG.
    private func pasteFromClipboard() {
        let pb = NSPasteboard.general
        if let urls = pb.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL], !urls.isEmpty {
            urls.forEach { model.addAttachment(copying: $0) }
            return
        }
        if let image = NSImage(pasteboard: pb), let tiff = image.tiffRepresentation,
           let png = NSBitmapImageRep(data: tiff)?.representation(using: .png, properties: [:]) {
            let formatter = DateFormatter()
            formatter.dateFormat = "yyyy-MM-dd-HHmmss"
            model.addAttachment(data: png, fileName: "pasted-\(formatter.string(from: Date())).png")
            return
        }
        model.errorMessage = "The clipboard has no image or file to attach."
    }

}
