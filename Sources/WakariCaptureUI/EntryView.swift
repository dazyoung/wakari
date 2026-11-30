import SwiftUI
import WakariCore

/// A saved capture: title and details, transcript, notes, attachments, and the summary at the end.
struct EntryView: View {
    var entry: InboxEntry
    @ObservedObject var model: CaptureModel
    @ObservedObject var state: AppViewState
    var shell: CaptureShell

    private var isEditing: Bool { state.editingURL == entry.url }

    private var capture: Capture { entry.capture }
    private var folder: URL { entry.url.deletingLastPathComponent() }

    var body: some View {
        ScrollView {
            if isEditing {
                editor
            } else {
                reader
            }
        }
        .onDisappear { if isEditing { cancelEditing() } }
    }

    // MARK: Reading

    private var reader: some View {
            VStack(alignment: .leading, spacing: 22) {
                header

                VStack(alignment: .leading, spacing: 8) {
                    SectionLabel("Transcript")
                    Text(capture.transcript.isEmpty ? "No speech was captured." : capture.transcript)
                        .font(.system(size: 16))
                        .lineSpacing(5)
                        .foregroundStyle(capture.transcript.isEmpty ? .secondary : .primary)
                        .textSelection(.enabled)
                }

                if !capture.notes.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    Card("Notes") {
                        Text(inlineMarkdown(capture.notes))
                            .font(.system(size: 14))
                            .textSelection(.enabled)
                    }
                }

                if !capture.attachments.isEmpty {
                    Card("Attachments") {
                        LazyVGrid(columns: [GridItem(.adaptive(minimum: 120), spacing: 12)], alignment: .leading, spacing: 12) {
                            ForEach(capture.attachments, id: \.self) { a in
                                let url = folder.appendingPathComponent(a.path)
                                AttachmentTile(url: url, size: 120, onOpen: { shell.open(url) }, onRemove: nil)
                            }
                        }
                    }
                }

                summaryCard
            }
            .padding(.horizontal, 32)
            .padding(.vertical, 26)
            .frame(maxWidth: 760, alignment: .leading)
            .frame(maxWidth: .infinity)
    }

    // MARK: Editing

    private var editor: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(alignment: .center, spacing: 10) {
                TextField("Untitled capture", text: $state.editTopic)
                    .textFieldStyle(.plain)
                    .font(.system(size: 26, weight: .bold))
                Spacer()
                Button("Cancel", action: cancelEditing)
                    .keyboardShortcut(.cancelAction)
                Button("Save", action: saveEditing)
                    .keyboardShortcut("s", modifiers: .command)
                    .buttonStyle(.borderedProminent)
            }
            TopicSuggestions(text: $state.editTopic, knowledge: model.knowledge)
            Text("Fix misheard words or names, then Save. The summary is rewritten and the file in your inbox is updated.")
                .font(.callout)
                .foregroundStyle(.secondary)

            VStack(alignment: .leading, spacing: 8) {
                SectionLabel("Transcript")
                editorBox(text: $state.editTranscript, minHeight: 220, size: 16)
            }
            VStack(alignment: .leading, spacing: 8) {
                SectionLabel("Notes")
                editorBox(text: $state.editNotes, minHeight: 120, size: 14)
            }
        }
        .padding(.horizontal, 32)
        .padding(.vertical, 26)
        .frame(maxWidth: 760, alignment: .leading)
        .frame(maxWidth: .infinity)
    }

    private func editorBox(text: Binding<String>, minHeight: CGFloat, size: CGFloat) -> some View {
        TextEditor(text: text)
            .font(.system(size: size))
            .lineSpacing(4)
            .scrollContentBackground(.hidden)
            .padding(10)
            .frame(minHeight: minHeight)
            .background(Theme.cardFill, in: RoundedRectangle(cornerRadius: Theme.cardRadius, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: Theme.cardRadius, style: .continuous).strokeBorder(Theme.accent.opacity(0.35)))
    }

    private func startEditing() {
        state.editTopic = capture.cleanTopic ?? ""
        state.editTranscript = capture.transcript
        state.editNotes = capture.notes
        state.editingURL = entry.url
    }

    private func cancelEditing() {
        state.editingURL = nil
    }

    private func saveEditing() {
        if model.saveEdits(to: entry.url, topic: state.editTopic, transcript: state.editTranscript, notes: state.editNotes) {
            state.editingURL = nil
        }
    }

    private var header: some View {
        HStack(alignment: .top) {
            VStack(alignment: .leading, spacing: 6) {
                Text(MarkdownRenderer.title(for: capture))
                    .font(.system(size: 26, weight: .bold))
                    .textSelection(.enabled)
                HStack(spacing: 8) {
                    Text(capture.startedAt.formatted(date: .abbreviated, time: .shortened))
                    Text("·")
                    Text(durationLabel(capture.duration))
                    if let model = capture.transcriptionModel {
                        Text("·")
                        Text(model.replacingOccurrences(of: "openai_whisper-", with: "Whisper "))
                    }
                    if let edited = capture.editedAt {
                        Text("·")
                        Text("edited \(edited.formatted(.relative(presentation: .named)))")
                    }
                }
                .font(.callout)
                .foregroundStyle(.secondary)
            }
            Spacer()
            HStack(spacing: 2) {
                Button(action: startEditing) {
                    Label("Edit", systemImage: "pencil")
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
                .keyboardShortcut("e", modifiers: .command)
                .help("Edit the title, transcript and notes (⌘E)")
                .padding(.trailing, 6)
                IconButton(systemImage: "folder", help: "Show in Finder") { shell.reveal(entry.url) }
                IconButton(systemImage: "arrow.up.forward.square", help: "Open in your Markdown editor") { shell.open(entry.url) }
            }
        }
    }

    @ViewBuilder private var summaryCard: some View {
        let busy = model.summarizing.contains(entry.url)
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Label("Summary", systemImage: "sparkles")
                    .font(.system(size: 11, weight: .semibold))
                    .textCase(.uppercase)
                    .foregroundStyle(Theme.accent)
                Spacer()
                Button(capture.summary == nil ? "Summarize" : "Regenerate") { model.summarize(entry.url) }
                    .buttonStyle(.borderless)
                    .disabled(busy)
            }
            if busy {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text("Writing a summary…").foregroundStyle(.secondary)
                }
            } else if let summary = capture.summary {
                Text(inlineMarkdown(summary))
                    .font(.system(size: 15))
                    .lineSpacing(4)
                    .textSelection(.enabled)
                if let m = capture.summaryModel {
                    Text("Written by \(m)").font(.caption).foregroundStyle(.tertiary)
                }
            } else {
                Text("No summary yet.").foregroundStyle(.secondary)
            }
            if let error = model.summaryErrors[entry.url] {
                Label(error, systemImage: "exclamationmark.triangle.fill")
                    .font(.callout)
                    .foregroundStyle(.orange)
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            LinearGradient(colors: [Theme.accent.opacity(0.10), Theme.accent.opacity(0.04)], startPoint: .topLeading, endPoint: .bottomTrailing),
            in: RoundedRectangle(cornerRadius: Theme.cardRadius, style: .continuous)
        )
        .overlay(RoundedRectangle(cornerRadius: Theme.cardRadius, style: .continuous).strokeBorder(Theme.accent.opacity(0.18)))
    }
}
