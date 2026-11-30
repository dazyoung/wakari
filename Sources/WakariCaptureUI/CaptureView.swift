import SwiftUI
import UniformTypeIdentifiers
import WakariCore
import WakariTranscription

/// What the platform shell provides to the shared views: things SwiftUI can't do portably.
public struct CaptureShell {
    /// Shown at the top of the panel, e.g. "0.2.1".
    public var appVersion: String
    public var hotkeyLabel: String
    public var reveal: (URL) -> Void
    public var open: (URL) -> Void
    public var openSettings: () -> Void
    /// Pick files to attach. nil hides the button.
    public var addFiles: (() -> Void)?
    /// Take a screenshot and attach it. nil hides the button.
    public var takeScreenshot: (() -> Void)?
    /// Attach an image from the clipboard. nil hides the button.
    public var pasteImage: (() -> Void)?

    public init(appVersion: String, hotkeyLabel: String, reveal: @escaping (URL) -> Void, open: @escaping (URL) -> Void,
                openSettings: @escaping () -> Void, addFiles: (() -> Void)? = nil,
                takeScreenshot: (() -> Void)? = nil, pasteImage: (() -> Void)? = nil) {
        self.appVersion = appVersion
        self.hotkeyLabel = hotkeyLabel
        self.reveal = reveal
        self.open = open
        self.openSettings = openSettings
        self.addFiles = addFiles
        self.takeScreenshot = takeScreenshot
        self.pasteImage = pasteImage
    }
}

/// UI state for `CaptureView`. Kept in an ObservableObject the shell owns rather than `@State`,
/// which also lets the shell switch tabs (e.g. "Show History" from the menu bar).
@MainActor
public final class CaptureViewState: ObservableObject {
    @Published public var tab: CaptureView.Tab = .capture
    @Published public var historySelection: URL?
    @Published public var historySearch = ""
    /// Overrides `CaptureShell.hotkeyLabel` when the shortcut changes at runtime.
    @Published public var hotkeyLabel: String?
    @Published var isDropTargeted = false

    public init() {}
}

/// The capture panel: a Capture tab (live transcript beside notes and attachments) and a History tab.
/// Plain SwiftUI so it can be reused on iPhone/iPad (where it would stack vertically).
public struct CaptureView: View {
    public enum Tab: Hashable { case capture, history }

    @ObservedObject var model: CaptureModel
    var shell: CaptureShell
    @ObservedObject var state: CaptureViewState

    var hotkeyLabel: String { state.hotkeyLabel ?? shell.hotkeyLabel }

    public init(model: CaptureModel, shell: CaptureShell, state: CaptureViewState) {
        self.model = model
        self.shell = shell
        self.state = state
    }

    public var body: some View {
        VStack(spacing: 10) {
            ZStack {
                Picker("", selection: $state.tab) {
                    Text("Capture").tag(Tab.capture)
                    Text("History").tag(Tab.history)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .frame(maxWidth: 260)
                HStack {
                    Spacer()
                    Text("v\(shell.appVersion)")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary)
                        .help("Wakari Capture version \(shell.appVersion)")
                }
            }

            switch state.tab {
            case .capture: captureTab
            case .history: HistoryView(model: model, shell: shell, state: state)
            }
        }
        .padding(12)
        .onChange(of: state.tab) { if state.tab == .history { model.refreshHistory() } }
    }

    private var captureTab: some View {
        VStack(spacing: 10) {
            header
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .top, spacing: 10) {
                    transcriptPane.frame(minWidth: 280)
                    VStack(spacing: 10) {
                        notesPane
                        attachmentsPane
                    }
                    .frame(minWidth: 240)
                }
                VStack(spacing: 10) {
                    transcriptPane
                    notesPane
                    attachmentsPane
                }
            }
            footer
        }
        .onDrop(of: [.fileURL], isTargeted: $state.isDropTargeted, perform: handleDrop)
        .overlay {
            if state.isDropTargeted {
                RoundedRectangle(cornerRadius: 8)
                    .strokeBorder(Color.accentColor, style: StrokeStyle(lineWidth: 2, dash: [6]))
                    .overlay(Text("Drop to attach").font(.headline).padding(8).background(.regularMaterial, in: Capsule()))
            }
        }
    }

    private func handleDrop(_ providers: [NSItemProvider]) -> Bool {
        var handled = false
        for provider in providers where provider.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) {
            handled = true
            _ = provider.loadObject(ofClass: URL.self) { url, _ in
                guard let url else { return }
                Task { @MainActor in model.addAttachment(copying: url) }
            }
        }
        return handled
    }

    // MARK: Header

    private var header: some View {
        HStack(spacing: 10) {
            recordButton
            TextField("Topic (optional)", text: $model.topic)
                .textFieldStyle(.roundedBorder)
            timer
        }
    }

    private var recordButton: some View {
        Button(action: model.toggle) {
            HStack(spacing: 6) {
                Image(systemName: model.isRecording ? "stop.fill" : "mic.fill")
                Text(buttonTitle)
            }
            .frame(minWidth: 84)
        }
        .buttonStyle(.borderedProminent)
        .tint(model.isRecording ? .red : .accentColor)
        .disabled(model.phase == .starting || model.phase == .finishing)
        .help("Start or stop dictation (\(hotkeyLabel))")
    }

    private var buttonTitle: String {
        switch model.phase {
        case .idle: "Record"
        case .starting: "Starting…"
        case .recording: "Stop"
        case .finishing: "Saving…"
        }
    }

    @ViewBuilder private var timer: some View {
        if let start = model.startedAt, model.isRecording {
            TimelineView(.periodic(from: start, by: 1)) { ctx in
                Text(Self.elapsed(from: start, to: ctx.date))
                    .monospacedDigit()
                    .foregroundStyle(.red)
            }
            LevelMeter(level: model.snapshot.level).frame(width: 36, height: 10)
        }
    }

    static func elapsed(from: Date, to: Date) -> String {
        let s = max(0, Int(to.timeIntervalSince(from)))
        return String(format: "%d:%02d", s / 60, s % 60)
    }

    // MARK: Panes

    private var transcriptPane: some View {
        GroupBox {
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading) {
                        transcriptText
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .textSelection(.enabled)
                        Color.clear.frame(height: 1).id("end")
                    }
                }
                .onChange(of: model.snapshot) {
                    proxy.scrollTo("end", anchor: .bottom)
                }
            }
            .frame(minHeight: 180)
        } label: {
            Label("Transcript", systemImage: "waveform")
        }
    }

    private var transcriptText: Text {
        let s = model.snapshot
        if s.confirmed.isEmpty && s.pending.isEmpty {
            return Text(placeholder).foregroundColor(.secondary)
        }
        var t = Text(s.confirmed)
        if !s.pending.isEmpty {
            t = t + Text((s.confirmed.isEmpty ? "" : " ") + s.pending).foregroundColor(.secondary)
        }
        return t
    }

    private var placeholder: String {
        switch model.phase {
        case .recording: return "Listening…"
        case .starting: return "Starting microphone…"
        case .finishing: return "Finishing transcript…"
        case .idle:
            switch model.transcriberStatus {
            case .downloading(let p): return "Downloading speech model… \(Int(p * 100))%"
            case .loading: return "Loading speech model…"
            case .failed(let msg): return "Speech model failed to load: \(msg)"
            case .ready, .notLoaded: return "Press \(hotkeyLabel) or Record and start talking."
            }
        }
    }

    private var notesPane: some View {
        GroupBox {
            TextEditor(text: $model.notes)
                .font(.body)
                .scrollContentBackground(.hidden)
                .frame(minHeight: 110)
        } label: {
            Label("Notes", systemImage: "square.and.pencil")
        }
    }

    private var attachmentsPane: some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 6) {
                if model.stagedAttachments.isEmpty {
                    Text("Drop files here, or add a file or screenshot.")
                        .font(.caption).foregroundStyle(.secondary)
                } else {
                    ScrollView(.horizontal) {
                        HStack(spacing: 8) {
                            ForEach(model.stagedAttachments, id: \.self) { url in
                                AttachmentChip(url: url, onOpen: { shell.open(url) }, onRemove: { model.removeAttachment(url) })
                            }
                        }
                    }
                }
                HStack(spacing: 8) {
                    if let addFiles = shell.addFiles {
                        Button(action: addFiles) { Label("File…", systemImage: "paperclip") }
                    }
                    if let takeScreenshot = shell.takeScreenshot {
                        Button(action: takeScreenshot) { Label("Screenshot", systemImage: "camera.viewfinder") }
                    }
                    if let pasteImage = shell.pasteImage {
                        Button(action: pasteImage) { Label("Paste", systemImage: "doc.on.clipboard") }
                    }
                }
                .controlSize(.small)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        } label: {
            Label("Attachments", systemImage: "paperclip")
        }
    }

    // MARK: Footer

    private var footer: some View {
        HStack(spacing: 8) {
            if let error = model.errorMessage {
                Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange)
                Text(error).lineLimit(2).font(.caption)
            } else if let url = model.lastSaved {
                Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                Text("Saved \(url.lastPathComponent)").lineLimit(1).truncationMode(.middle).font(.caption)
                if model.summarizing.contains(url) {
                    ProgressView().controlSize(.mini)
                    Text("Summarizing…").font(.caption).foregroundStyle(.secondary)
                }
                Button("View") {
                    state.historySelection = url
                    state.tab = .history
                }
                .buttonStyle(.link).font(.caption)
            } else {
                Text(statusLine).font(.caption).foregroundStyle(.secondary).lineLimit(1)
            }
            Spacer()
            if model.isRecording {
                Button("Discard", role: .destructive, action: model.discard).font(.caption)
            }
            Button(action: shell.openSettings) { Image(systemName: "gearshape") }
                .buttonStyle(.borderless)
                .help("Settings")
        }
    }

    private var statusLine: String {
        let short = model.modelName.replacingOccurrences(of: "openai_whisper-", with: "")
        switch model.transcriberStatus {
        case .ready: return "Whisper \(short) · on-device · saves to \(model.settings.inboxFolder.path)"
        case .notLoaded: return "Whisper \(short) · loads when needed"
        case .downloading(let p): return "Downloading Whisper \(short)… \(Int(p * 100))%"
        case .loading: return "Loading Whisper \(short)…"
        case .failed: return "Model failed to load. Check Settings."
        }
    }
}

struct LevelMeter: View {
    var level: Float
    var body: some View {
        GeometryReader { geo in
            ZStack(alignment: .leading) {
                Capsule().fill(Color.secondary.opacity(0.2))
                Capsule().fill(Color.red.opacity(0.8))
                    .frame(width: geo.size.width * CGFloat(min(max(level, 0), 1)))
            }
        }
        .animation(.linear(duration: 0.1), value: level)
    }
}
