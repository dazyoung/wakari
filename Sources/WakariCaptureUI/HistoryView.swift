import SwiftUI
import WakariCore

#if canImport(AppKit)
import AppKit
typealias PlatformImage = NSImage
extension Image {
    init(platformImage: PlatformImage) { self.init(nsImage: platformImage) }
}
#elseif canImport(UIKit)
import UIKit
typealias PlatformImage = UIImage
extension Image {
    init(platformImage: PlatformImage) { self.init(uiImage: platformImage) }
}
#endif

/// Previous captures from the inbox: a list on the left, the selected capture on the right.
struct HistoryView: View {
    @ObservedObject var model: CaptureModel
    var shell: CaptureShell
    @ObservedObject var state: CaptureViewState

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            VStack(spacing: 6) {
                TextField("Search", text: $state.historySearch)
                    .textFieldStyle(.roundedBorder)
                List(filtered, selection: $state.historySelection) { entry in
                    HistoryRow(entry: entry, summarizing: model.summarizing.contains(entry.url))
                        .tag(entry.url)
                }
                .listStyle(.sidebar)
                .overlay {
                    if model.history.isEmpty {
                        Text("No captures yet.").foregroundStyle(.secondary)
                    }
                }
            }
            .frame(minWidth: 200, idealWidth: 240, maxWidth: 300)

            Group {
                if let entry = model.history.first(where: { $0.url == state.historySelection }) {
                    HistoryDetail(entry: entry, model: model, shell: shell)
                } else {
                    Text("Select a capture").foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
            .frame(minWidth: 320, maxWidth: .infinity, maxHeight: .infinity)
        }
        .frame(minHeight: 260)
        .onAppear {
            model.refreshHistory()
        }
        .onChange(of: model.history) {
            if state.historySelection == nil || !model.history.contains(where: { $0.url == state.historySelection }) {
                state.historySelection = model.history.first?.url
            }
        }
    }

    private var filtered: [InboxEntry] {
        let q = state.historySearch.trimmingCharacters(in: .whitespaces)
        guard !q.isEmpty else { return model.history }
        return model.history.filter { e in
            let c = e.capture
            return [c.topic ?? "", c.transcript, c.notes, c.summary ?? ""].contains { $0.localizedCaseInsensitiveContains(q) }
        }
    }
}

struct HistoryRow: View {
    var entry: InboxEntry
    var summarizing: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 4) {
                Text(MarkdownRenderer.title(for: entry.capture)).font(.headline).lineLimit(1)
                if !entry.capture.attachments.isEmpty {
                    Image(systemName: "paperclip").font(.caption).foregroundStyle(.secondary)
                }
            }
            Text(Self.subtitle(entry.capture)).font(.caption).foregroundStyle(.secondary)
            Text(preview).font(.caption).foregroundStyle(.secondary).lineLimit(2)
        }
        .padding(.vertical, 2)
    }

    private var preview: String {
        if summarizing { return "Summarizing…" }
        let c = entry.capture
        let source = c.summary ?? (c.transcript.isEmpty ? c.notes : c.transcript)
        return source.replacingOccurrences(of: "\n", with: " ")
    }

    static func subtitle(_ c: Capture) -> String {
        let date = c.startedAt.formatted(date: .abbreviated, time: .shortened)
        let s = Int(c.duration.rounded())
        return "\(date) · \(s / 60):\(String(format: "%02d", s % 60))"
    }
}

struct HistoryDetail: View {
    var entry: InboxEntry
    @ObservedObject var model: CaptureModel
    var shell: CaptureShell

    private var capture: Capture { entry.capture }
    private var folder: URL { entry.url.deletingLastPathComponent() }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                HStack(alignment: .firstTextBaseline) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(MarkdownRenderer.title(for: capture)).font(.title3.bold())
                        Text(HistoryRow.subtitle(capture)).font(.caption).foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button { shell.reveal(entry.url) } label: { Image(systemName: "folder") }
                        .buttonStyle(.borderless).help("Show file")
                    Button { shell.open(entry.url) } label: { Image(systemName: "arrow.up.forward.square") }
                        .buttonStyle(.borderless).help("Open in your Markdown editor")
                }

                section("Transcript") {
                    Text(capture.transcript.isEmpty ? "No speech captured." : capture.transcript)
                        .foregroundStyle(capture.transcript.isEmpty ? .secondary : .primary)
                        .textSelection(.enabled)
                }

                if !capture.notes.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    section("Notes") {
                        Text(markdown(capture.notes)).textSelection(.enabled)
                    }
                }

                if !capture.attachments.isEmpty {
                    section("Attachments") {
                        LazyVGrid(columns: [GridItem(.adaptive(minimum: 120), spacing: 8)], alignment: .leading, spacing: 8) {
                            ForEach(capture.attachments, id: \.self) { a in
                                let url = folder.appendingPathComponent(a.path)
                                AttachmentChip(url: url, large: true, onOpen: { shell.open(url) }, onRemove: nil)
                            }
                        }
                    }
                }

                summarySection
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.trailing, 6)
        }
    }

    @ViewBuilder private var summarySection: some View {
        let busy = model.summarizing.contains(entry.url)
        section("Summary") {
            VStack(alignment: .leading, spacing: 8) {
                if busy {
                    HStack { ProgressView().controlSize(.small); Text("Summarizing…").foregroundStyle(.secondary) }
                } else if let summary = capture.summary {
                    Text(markdown(summary)).textSelection(.enabled)
                    if let m = capture.summaryModel {
                        Text("Generated by \(m)").font(.caption2).foregroundStyle(.secondary)
                    }
                } else {
                    Text("No summary yet.").foregroundStyle(.secondary)
                }
                if let error = model.summaryErrors[entry.url] {
                    Label(error, systemImage: "exclamationmark.triangle.fill")
                        .font(.caption).foregroundStyle(.orange)
                }
                Button(capture.summary == nil ? "Summarize" : "Regenerate") { model.summarize(entry.url) }
                    .controlSize(.small)
                    .disabled(busy)
            }
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Color.accentColor.opacity(0.07), in: RoundedRectangle(cornerRadius: 8))
        }
    }

    private func section<Content: View>(_ title: String, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title).font(.headline)
            content()
        }
    }

    /// Inline Markdown (bold, links, lists stay as text lines).
    private func markdown(_ s: String) -> AttributedString {
        (try? AttributedString(markdown: s, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace))) ?? AttributedString(s)
    }
}

/// A thumbnail (for images) or a file icon, with optional remove button.
struct AttachmentChip: View {
    var url: URL
    var large = false
    var onOpen: () -> Void
    var onRemove: (() -> Void)?

    var body: some View {
        let size: CGFloat = large ? 120 : 64
        VStack(spacing: 3) {
            ZStack(alignment: .topTrailing) {
                Button(action: onOpen) {
                    Group {
                        if let image = thumbnail {
                            Image(platformImage: image).resizable().scaledToFill()
                        } else {
                            Image(systemName: "doc").font(.system(size: size / 3)).foregroundStyle(.secondary)
                        }
                    }
                    .frame(width: size, height: size * 0.75)
                    .clipShape(RoundedRectangle(cornerRadius: 6))
                    .background(RoundedRectangle(cornerRadius: 6).fill(Color.secondary.opacity(0.1)))
                }
                .buttonStyle(.plain)
                .help(url.lastPathComponent)
                if let onRemove {
                    Button(action: onRemove) {
                        Image(systemName: "xmark.circle.fill").foregroundStyle(.white, .black.opacity(0.6))
                    }
                    .buttonStyle(.plain)
                    .padding(2)
                }
            }
            Text(url.lastPathComponent).font(.caption2).lineLimit(1).truncationMode(.middle).frame(width: size)
        }
    }

    private var thumbnail: PlatformImage? {
        let ext = url.pathExtension.lowercased()
        guard ["png", "jpg", "jpeg", "gif", "heic", "webp", "tiff", "bmp"].contains(ext) else { return nil }
        #if canImport(AppKit)
        return NSImage(contentsOf: url)
        #else
        return UIImage(contentsOfFile: url.path)
        #endif
    }
}
