import SwiftUI
import UniformTypeIdentifiers
import WakariCore
import WakariTranscription

/// The live capture screen: topic, recording pill, the transcript in large type, then notes and attachments.
struct NowView: View {
    @ObservedObject var model: CaptureModel
    @ObservedObject var state: AppViewState
    var shell: CaptureShell

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            header
            transcript
            HStack(alignment: .top, spacing: 14) {
                notesCard
                attachmentsCard
                    .frame(width: 280)
            }
            .frame(height: 190)
            statusBar
        }
        .padding(.horizontal, 28)
        .padding(.top, 22)
        .padding(.bottom, 14)
        .onDrop(of: [.fileURL], isTargeted: $state.isDropTargeted, perform: handleDrop)
        .overlay { if state.isDropTargeted { dropOverlay } }
        .animation(.easeOut(duration: 0.15), value: state.isDropTargeted)
    }

    // MARK: Header

    private var header: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .center, spacing: 14) {
                TextField("Topic", text: $model.topic)
                    .textFieldStyle(.plain)
                    .font(.system(size: 26, weight: .bold))
                RecordPill(model: model, hotkeyLabel: state.hotkeyLabel)
            }
            TopicSuggestions(text: $model.topic, knowledge: model.knowledge)
        }
    }

    // MARK: Transcript

    private var transcript: some View {
        ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    transcriptText
                        .font(.system(size: 18))
                        .lineSpacing(6)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .textSelection(.enabled)
                    Color.clear.frame(height: 1).id("end")
                }
                .padding(.trailing, 6)
            }
            .onChange(of: model.snapshot) {
                withAnimation(.easeOut(duration: 0.2)) { proxy.scrollTo("end", anchor: .bottom) }
            }
        }
        .frame(maxHeight: .infinity)
    }

    private var transcriptText: Text {
        let s = model.snapshot
        if s.confirmed.isEmpty && s.pending.isEmpty {
            return Text(placeholder).foregroundColor(.secondary.opacity(0.7))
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
        case .starting: return "Starting the microphone…"
        case .finishing: return "Finishing the transcript…"
        case .idle:
            switch model.transcriberStatus {
            case .downloading(let p): return "Downloading the speech model… \(Int(p * 100))%"
            case .loading: return "Loading the speech model…"
            case .failed(let msg): return "The speech model failed to load: \(msg)"
            case .ready, .notLoaded: return "Press \(state.hotkeyLabel) anywhere, or Record, and start talking."
            }
        }
    }

    // MARK: Cards

    private var notesCard: some View {
        Card("Notes") {
            ZStack(alignment: .topLeading) {
                if model.notes.isEmpty {
                    Text("Type anything you want to remember…")
                        .foregroundStyle(.tertiary)
                        .padding(.top, 1)
                        .allowsHitTesting(false)
                }
                TextEditor(text: $model.notes)
                    .font(.system(size: 14))
                    .scrollContentBackground(.hidden)
                    .padding(.leading, -5)
            }
        }
    }

    private var attachmentsCard: some View {
        Card("Attachments", accessory: { attachButtons }) {
            if model.stagedAttachments.isEmpty {
                VStack(spacing: 6) {
                    Image(systemName: "arrow.down.doc").font(.title2).foregroundStyle(.tertiary)
                    Text("Drop files anywhere")
                        .font(.callout).foregroundStyle(.secondary)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 10) {
                        ForEach(model.stagedAttachments, id: \.self) { url in
                            AttachmentTile(url: url, onOpen: { shell.open(url) }, onRemove: { model.removeAttachment(url) })
                                .transition(.scale.combined(with: .opacity))
                        }
                    }
                    .animation(.spring(response: 0.3), value: model.stagedAttachments)
                }
                Spacer(minLength: 0)
            }
        }
    }

    private var attachButtons: some View {
        HStack(spacing: 2) {
            if let addFiles = shell.addFiles {
                IconButton(systemImage: "paperclip", help: "Attach files", action: addFiles)
            }
            if let takeScreenshot = shell.takeScreenshot {
                IconButton(systemImage: "camera.viewfinder", help: "Take a screenshot", action: takeScreenshot)
            }
            if let pasteImage = shell.pasteImage {
                IconButton(systemImage: "doc.on.clipboard", help: "Paste an image or file", action: pasteImage)
            }
        }
    }

    // MARK: Status

    private var statusBar: some View {
        HStack(spacing: 8) {
            if let error = model.errorMessage {
                Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange)
                Text(error).lineLimit(2)
            } else if let url = model.lastSaved {
                Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                Text("Saved")
                if model.summarizing.contains(url) {
                    Text("· summarizing").foregroundStyle(.secondary)
                    ProgressView().controlSize(.mini)
                }
                Button("Open") { state.route = .entry(url) }
                    .buttonStyle(.link)
            } else {
                Image(systemName: "lock.fill").foregroundStyle(.tertiary)
                Text(statusLine).foregroundStyle(.secondary)
            }
            Spacer()
        }
        .font(.callout)
        .lineLimit(1)
    }

    private var statusLine: String {
        let short = CaptureSettings.modelChoices.first { $0.id == model.modelName }?
            .label.components(separatedBy: " · ").first ?? model.modelName.replacingOccurrences(of: "openai_whisper-", with: "")
        switch model.transcriberStatus {
        case .ready: return "Whisper \(short) · transcribed on this Mac"
        case .notLoaded: return "Whisper \(short) · loads when you start"
        case .downloading(let p): return "Downloading Whisper \(short)… \(Int(p * 100))%"
        case .loading: return "Loading Whisper \(short)…"
        case .failed: return "The speech model failed to load. Check Settings."
        }
    }

    // MARK: Drop

    private var dropOverlay: some View {
        RoundedRectangle(cornerRadius: 18, style: .continuous)
            .fill(Theme.accent.opacity(0.08))
            .overlay(
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .strokeBorder(Theme.accent, style: StrokeStyle(lineWidth: 2, dash: [7, 5]))
            )
            .overlay(
                Label("Drop to attach", systemImage: "paperclip")
                    .font(.headline)
                    .padding(.horizontal, 16).padding(.vertical, 10)
                    .background(.regularMaterial, in: Capsule())
            )
            .padding(10)
            .allowsHitTesting(false)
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
}

struct IconButton: View {
    var systemImage: String
    var help: String
    var action: () -> Void

    var body: some View {
        Button(action: action) {
            Image(systemName: systemImage)
                .font(.system(size: 12, weight: .medium))
                .frame(width: 24, height: 22)
                .contentShape(Rectangle())
        }
        .buttonStyle(.borderless)
        .foregroundStyle(.secondary)
        .help(help)
    }
}
