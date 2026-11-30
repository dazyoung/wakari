import SwiftUI
import WakariCore

/// The main window: a sidebar of captures (grouped by day, searchable) and the selected screen.
public struct AppShellView: View {
    @ObservedObject var model: CaptureModel
    @ObservedObject var state: AppViewState
    var shell: CaptureShell

    public init(model: CaptureModel, state: AppViewState, shell: CaptureShell) {
        self.model = model
        self.state = state
        self.shell = shell
    }

    public var body: some View {
        NavigationSplitView {
            sidebar
                .navigationSplitViewColumnWidth(min: 220, ideal: 260, max: 340)
        } detail: {
            detail
                .frame(minWidth: 460, maxWidth: .infinity, maxHeight: .infinity)
        }
        .tint(Theme.accent)
        .onAppear { model.refreshHistory() }
    }

    // MARK: Sidebar

    private var sidebar: some View {
        List(selection: $state.route) {
            Section {
                nowRow.tag(Route.now)
            }
            ForEach(groups, id: \.day) { group in
                Section(group.day) {
                    ForEach(group.entries) { entry in
                        EntryRow(entry: entry, summarizing: model.summarizing.contains(entry.url))
                            .tag(Route.entry(entry.url))
                            .contextMenu {
                                Button("Show in Finder") { shell.reveal(entry.url) }
                                Button("Open in Editor") { shell.open(entry.url) }
                                Button(entry.capture.summary == nil ? "Summarize" : "Regenerate Summary") { model.summarize(entry.url) }
                            }
                    }
                }
            }
            if groups.isEmpty && !state.search.isEmpty {
                Text("No captures match “\(state.search)”.")
                    .foregroundStyle(.secondary)
                    .font(.callout)
            }
        }
        .listStyle(.sidebar)
        .searchable(text: $state.search, placement: .sidebar, prompt: "Search captures")
        .safeAreaInset(edge: .bottom) { sidebarFooter }
    }

    private var nowRow: some View {
        HStack(spacing: 10) {
            ZStack {
                Circle().fill(model.isRecording ? Theme.recording : Theme.accent).frame(width: 22, height: 22)
                Image(systemName: model.isRecording ? "waveform" : "plus")
                    .font(.system(size: 11, weight: .bold))
                    .foregroundStyle(.white)
            }
            VStack(alignment: .leading, spacing: 1) {
                Text(model.isRecording ? "Recording…" : "New capture").fontWeight(.semibold)
                Text(model.isRecording ? "Tap to return" : state.hotkeyLabel)
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
        .padding(.vertical, 3)
    }

    private var sidebarFooter: some View {
        HStack(spacing: 8) {
            Button {
                state.route = .settings
            } label: {
                Label("Settings", systemImage: "gearshape")
                    .labelStyle(.titleAndIcon)
                    .foregroundStyle(state.route == .settings ? Theme.accent : .secondary)
            }
            .buttonStyle(.plain)
            Spacer()
            Text("v\(shell.appVersion)")
                .font(.system(size: 11, design: .rounded).monospacedDigit())
                .foregroundStyle(.tertiary)
                .help("Wakari Capture version \(shell.appVersion)")
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 10)
        .background(.bar)
    }

    private struct DayGroup { var day: String; var entries: [InboxEntry] }

    private var groups: [DayGroup] {
        let q = state.search.trimmingCharacters(in: .whitespaces)
        let entries = q.isEmpty ? model.history : model.history.filter { e in
            let c = e.capture
            return [c.topic ?? "", c.transcript, c.notes, c.summary ?? ""].contains { $0.localizedCaseInsensitiveContains(q) }
        }
        var result: [DayGroup] = []
        for entry in entries {
            let day = dayLabel(for: entry.capture.startedAt)
            if result.last?.day == day {
                result[result.count - 1].entries.append(entry)
            } else {
                result.append(DayGroup(day: day, entries: [entry]))
            }
        }
        return result
    }

    // MARK: Detail

    @ViewBuilder private var detail: some View {
        switch state.route {
        case .settings:
            shell.settingsView()
        case .entry(let url):
            if let entry = model.history.first(where: { $0.url == url }) {
                EntryView(entry: entry, model: model, state: state, shell: shell)
                    .id(url)
            } else {
                emptyDetail
            }
        case .now, nil:
            NowView(model: model, state: state, shell: shell)
        }
    }

    private var emptyDetail: some View {
        VStack(spacing: 8) {
            Image(systemName: "tray").font(.largeTitle).foregroundStyle(.tertiary)
            Text("This capture is no longer in the inbox.").foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

struct EntryRow: View {
    var entry: InboxEntry
    var summarizing: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(MarkdownRenderer.title(for: entry.capture))
                .fontWeight(.medium)
                .lineLimit(1)
            HStack(spacing: 6) {
                Text(entry.capture.startedAt.formatted(date: .omitted, time: .shortened))
                Text("·")
                Text(durationLabel(entry.capture.duration))
                if !entry.capture.attachments.isEmpty {
                    Image(systemName: "paperclip")
                }
                if summarizing {
                    ProgressView().controlSize(.mini)
                } else if entry.capture.summary != nil {
                    Image(systemName: "sparkles").foregroundStyle(Theme.accent.opacity(0.8))
                }
            }
            .font(.caption)
            .foregroundStyle(.secondary)
            Text(preview)
                .font(.caption)
                .foregroundStyle(.secondary)
                .lineLimit(2)
        }
        .padding(.vertical, 3)
    }

    private var preview: String {
        let c = entry.capture
        let source = c.summary ?? (c.transcript.isEmpty ? c.notes : c.transcript)
        return source.replacingOccurrences(of: "\n", with: " ").replacingOccurrences(of: "**", with: "")
    }
}
