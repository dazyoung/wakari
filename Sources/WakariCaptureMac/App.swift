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
    private var panel: NSPanel!
    private var settingsWindow: NSWindow?
    private var hotKey: HotKey?
    private var cancellables: Set<AnyCancellable> = []
    private let viewState = CaptureViewState()

    func applicationDidFinishLaunching(_ notification: Notification) {
        setUpStatusItem()
        setUpPanel()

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
            .sink { [weak self] phase in self?.updateIcon(phase) }
            .store(in: &cancellables)

        model.warmUp()
        model.refreshHistory()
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
        } else {
            togglePanel()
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
        let history = NSMenuItem(title: "Show History", action: #selector(showHistory), keyEquivalent: "")
        history.target = self
        menu.addItem(history)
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

    /// Replaces the global shortcut. Returns false if it couldn't be registered.
    private func registerHotKey(_ combo: HotKey.Combo) -> Bool {
        hotKey = nil // unregister the old one first
        guard let key = HotKey(combo, action: { [weak self] in self?.hotKeyPressed() }) else { return false }
        hotKey = key
        viewState.hotkeyLabel = combo.label
        return true
    }

    @objc private func showHistory() {
        viewState.tab = .history
        showPanel(activate: true)
    }

    @objc private func openInbox() {
        let folder = settings.inboxFolder
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        NSWorkspace.shared.open(folder)
    }

    // MARK: Panel

    private func setUpPanel() {
        panel = NSPanel(
            contentRect: NSRect(x: 0, y: 0, width: 780, height: 460),
            styleMask: [.titled, .closable, .resizable, .fullSizeContentView, .nonactivatingPanel],
            backing: .buffered,
            defer: true
        )
        panel.title = "Wakari Capture"
        panel.titleVisibility = .hidden
        panel.titlebarAppearsTransparent = true
        panel.isFloatingPanel = true
        panel.level = .floating
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.becomesKeyOnlyIfNeeded = true
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.minSize = NSSize(width: 560, height: 380)
        panel.delegate = self
        panel.setFrameAutosaveName("WakariCapturePanel")

        let shell = CaptureShell(
            appVersion: appVersion,
            hotkeyLabel: combo.label,
            reveal: { NSWorkspace.shared.activateFileViewerSelecting([$0]) },
            open: { NSWorkspace.shared.open($0) },
            openSettings: { [weak self] in self?.openSettings() },
            addFiles: { [weak self] in self?.chooseFiles() },
            takeScreenshot: { [weak self] in self?.takeScreenshot() },
            pasteImage: { [weak self] in self?.pasteFromClipboard() }
        )
        let view = CaptureView(model: model, shell: shell, state: viewState)
        panel.contentView = NSHostingView(rootView: view)
        if !panel.setFrameUsingName("WakariCapturePanel") {
            positionPanelUnderStatusItem()
        }
    }

    private func positionPanelUnderStatusItem() {
        guard let buttonWindow = statusItem.button?.window, let screen = buttonWindow.screen ?? NSScreen.main else {
            panel.center(); return
        }
        let anchor = buttonWindow.frame
        var origin = NSPoint(x: anchor.midX - panel.frame.width / 2, y: anchor.minY - panel.frame.height - 6)
        origin.x = min(max(origin.x, screen.visibleFrame.minX + 8), screen.visibleFrame.maxX - panel.frame.width - 8)
        panel.setFrameOrigin(origin)
    }

    private func togglePanel() {
        if panel.isVisible {
            panel.orderOut(nil)
        } else {
            showPanel(activate: true)
        }
    }

    /// `activate: false` shows the panel without taking focus from the app you're in, so the hotkey
    /// doesn't interrupt what you're doing. Click into Notes to type.
    private func showPanel(activate: Bool) {
        if activate {
            NSApp.activate(ignoringOtherApps: true)
            panel.makeKeyAndOrderFront(nil)
        } else {
            panel.orderFrontRegardless()
        }
    }

    private func hotKeyPressed() {
        if model.phase == .idle {
            viewState.tab = .capture
            showPanel(activate: false)
        }
        model.toggle()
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
        let wasVisible = panel.isVisible
        panel.orderOut(nil)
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
                if wasVisible { self.showPanel(activate: false) }
                if FileManager.default.fileExists(atPath: file.path) {
                    self.model.addAttachment(moving: file)
                }
            }
        }
        do {
            try process.run()
        } catch {
            if wasVisible { showPanel(activate: false) }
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

    // MARK: Settings

    @objc private func openSettings() {
        if settingsWindow == nil {
            let host = NSHostingController(rootView: SettingsView(
                settings: settings,
                shortcut: shortcut,
                onChange: { [weak self] in self?.model.applySettings() },
                onDone: { [weak self] in self?.settingsWindow?.close() }
            ))
            let window = NSWindow(contentViewController: host)
            window.title = "Wakari Capture Settings · v\(appVersion)"
            window.styleMask = [.titled, .closable, .resizable]
            window.setContentSize(NSSize(width: 520, height: 640))
            window.minSize = NSSize(width: 480, height: 420)
            window.isReleasedWhenClosed = false
            settingsWindow = window
        }
        NSApp.activate(ignoringOtherApps: true)
        settingsWindow?.center()
        settingsWindow?.makeKeyAndOrderFront(nil)
    }
}

