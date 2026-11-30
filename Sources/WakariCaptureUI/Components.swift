import SwiftUI
import WakariCore
import WakariKnowledge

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

/// Wakari's small design system: one accent, soft cards, generous type.
public enum Theme {
    public static let accent = Color(red: 0.36, green: 0.40, blue: 0.96)   // indigo
    public static let recording = Color(red: 0.94, green: 0.27, blue: 0.27)
    static let cardRadius: CGFloat = 14
    static let cardStroke = Color.primary.opacity(0.08)
    static let cardFill = Color.primary.opacity(0.035)
}

/// A soft rounded surface with a small uppercase label.
struct Card<Content: View, Accessory: View>: View {
    var title: String?
    var accessory: Accessory
    var content: Content

    init(_ title: String? = nil, @ViewBuilder accessory: () -> Accessory, @ViewBuilder content: () -> Content) {
        self.title = title
        self.accessory = accessory()
        self.content = content()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if title != nil || !(Accessory.self == EmptyView.self) {
                HStack {
                    if let title { SectionLabel(title) }
                    Spacer()
                    accessory
                }
            }
            content
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Theme.cardFill, in: RoundedRectangle(cornerRadius: Theme.cardRadius, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: Theme.cardRadius, style: .continuous).strokeBorder(Theme.cardStroke))
    }
}

extension Card where Accessory == EmptyView {
    init(_ title: String? = nil, @ViewBuilder content: () -> Content) {
        self.init(title, accessory: { EmptyView() }, content: content)
    }
}

struct SectionLabel: View {
    var text: String
    init(_ text: String) { self.text = text }
    var body: some View {
        Text(text.uppercased())
            .font(.system(size: 11, weight: .semibold))
            .tracking(0.6)
            .foregroundStyle(.secondary)
    }
}

/// Live loudness bars.
struct Waveform: View {
    var levels: [Float]
    var color: Color = Theme.recording
    var bars = 18
    var height: CGFloat = 16

    var body: some View {
        let values = Self.resample(levels, to: bars)
        HStack(alignment: .center, spacing: 2) {
            ForEach(values.indices, id: \.self) { i in
                Capsule()
                    .fill(color)
                    .frame(width: 2.5, height: max(3, height * CGFloat(values[i])))
            }
        }
        .frame(height: height)
        .animation(.easeOut(duration: 0.12), value: values)
    }

    static func resample(_ levels: [Float], to n: Int) -> [Float] {
        guard !levels.isEmpty else { return Array(repeating: 0.08, count: n) }
        let tail = Array(levels.suffix(n))
        let padded = Array(repeating: Float(0.08), count: n - tail.count) + tail
        return padded.map { min(max($0, 0.08), 1) }
    }
}

/// The record / stop control: a rounded pill with a dot, timer, waveform and the shortcut.
struct RecordPill: View {
    @ObservedObject var model: CaptureModel
    var hotkeyLabel: String
    var compact = false

    var body: some View {
        Button(action: model.toggle) {
            HStack(spacing: 10) {
                Circle()
                    .fill(model.isRecording ? Theme.recording : Color.white)
                    .frame(width: 9, height: 9)
                    .overlay(Circle().stroke(Color.white.opacity(model.isRecording ? 0 : 0.6)))
                    .opacity(model.isRecording ? 1 : 0.95)
                if model.isRecording, let start = model.startedAt {
                    TimelineView(.periodic(from: start, by: 1)) { ctx in
                        Text(Self.elapsed(from: start, to: ctx.date))
                            .font(.system(.body, design: .rounded).monospacedDigit().weight(.semibold))
                    }
                    Waveform(levels: model.snapshot.levels, color: .white, bars: compact ? 12 : 16)
                    Text("Stop").fontWeight(.semibold)
                } else {
                    Text(title).fontWeight(.semibold)
                }
                if !compact {
                    Text(hotkeyLabel)
                        .font(.system(size: 11, weight: .medium, design: .rounded))
                        .padding(.horizontal, 6).padding(.vertical, 2)
                        .background(Color.white.opacity(0.18), in: Capsule())
                }
            }
            .foregroundStyle(.white)
            .padding(.horizontal, 14)
            .padding(.vertical, 8)
            .background(model.isRecording ? Color.black.opacity(0.82) : Theme.accent, in: Capsule())
            .shadow(color: .black.opacity(0.15), radius: 6, y: 2)
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .disabled(model.phase == .starting || model.phase == .finishing)
        .animation(.spring(response: 0.3, dampingFraction: 0.85), value: model.phase)
        .help("Start or stop dictation (\(hotkeyLabel))")
    }

    private var title: String {
        switch model.phase {
        case .idle: "Record"
        case .starting: "Starting…"
        case .recording: "Stop"
        case .finishing: "Saving…"
        }
    }

    static func elapsed(from: Date, to: Date) -> String {
        let s = max(0, Int(to.timeIntervalSince(from)))
        return String(format: "%d:%02d", s / 60, s % 60)
    }
}

/// A thumbnail (for images) or a file tile, with an optional remove button.
struct AttachmentTile: View {
    var url: URL
    var size: CGFloat = 76
    var onOpen: () -> Void
    var onRemove: (() -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            ZStack(alignment: .topTrailing) {
                Button(action: onOpen) {
                    ZStack {
                        RoundedRectangle(cornerRadius: 10, style: .continuous).fill(Color.primary.opacity(0.06))
                        if let image = thumbnail {
                            Image(platformImage: image).resizable().scaledToFill()
                        } else {
                            VStack(spacing: 4) {
                                Image(systemName: "doc.fill").font(.system(size: size / 4)).foregroundStyle(Theme.accent.opacity(0.8))
                                Text(url.pathExtension.uppercased()).font(.system(size: 9, weight: .bold)).foregroundStyle(.secondary)
                            }
                        }
                    }
                    .frame(width: size, height: size * 0.72)
                    .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                    .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).strokeBorder(Theme.cardStroke))
                }
                .buttonStyle(.plain)
                .help(url.lastPathComponent)
                if let onRemove {
                    Button(action: onRemove) {
                        Image(systemName: "xmark.circle.fill")
                            .symbolRenderingMode(.palette)
                            .foregroundStyle(.white, .black.opacity(0.55))
                    }
                    .buttonStyle(.plain)
                    .padding(3)
                }
            }
            Text(url.lastPathComponent)
                .font(.system(size: 10))
                .foregroundStyle(.secondary)
                .lineLimit(1).truncationMode(.middle)
                .frame(width: size, alignment: .leading)
        }
    }

    private var thumbnail: PlatformImage? {
        guard CaptureAttachment(path: url.lastPathComponent).isImage else { return nil }
        #if canImport(AppKit)
        return NSImage(contentsOf: url)
        #else
        return UIImage(contentsOfFile: url.path)
        #endif
    }
}

/// Inline Markdown (bold, italics, links) while keeping line breaks.
func inlineMarkdown(_ s: String) -> AttributedString {
    (try? AttributedString(markdown: s, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace))) ?? AttributedString(s)
}

/// "Today", "Yesterday", or a date, for grouping the sidebar.
func dayLabel(for date: Date, now: Date = Date()) -> String {
    let cal = Calendar.current
    if cal.isDateInToday(date) { return "Today" }
    if cal.isDateInYesterday(date) { return "Yesterday" }
    if let days = cal.dateComponents([.day], from: cal.startOfDay(for: date), to: cal.startOfDay(for: now)).day, days < 7 {
        return date.formatted(.dateTime.weekday(.wide))
    }
    return date.formatted(.dateTime.day().month(.wide).year())
}

func durationLabel(_ seconds: TimeInterval) -> String {
    let s = Int(seconds.rounded())
    return s < 60 ? "\(s)s" : "\(s / 60):\(String(format: "%02d", s % 60))"
}

/// Topic suggestions from the knowledge graph, shown under a topic field as chips.
/// Type to filter; click a chip to use that topic. Anything typed that isn't listed becomes a new topic.
struct TopicSuggestions: View {
    @Binding var text: String
    var knowledge: KnowledgeSnapshot

    var body: some View {
        let typed = text.trimmingCharacters(in: .whitespaces)
        let isKnown = knowledge.topics.contains { $0.label.caseInsensitiveCompare(typed) == .orderedSame }
        let suggestions = knowledge.topicSuggestions(for: typed)
        if !knowledge.topics.isEmpty {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    if !typed.isEmpty {
                        Label(isKnown ? "Existing topic" : "New topic", systemImage: isKnown ? "checkmark.circle.fill" : "plus.circle")
                            .font(.caption)
                            .foregroundStyle(isKnown ? Color.green : Color.secondary)
                            .padding(.trailing, 4)
                    }
                    ForEach(suggestions, id: \.self) { topic in
                        Button {
                            text = topic.label
                        } label: {
                            HStack(spacing: 4) {
                                Text(topic.label)
                                Text("\(topic.count)").foregroundStyle(.tertiary)
                            }
                            .font(.system(size: 12, weight: .medium))
                            .padding(.horizontal, 9).padding(.vertical, 4)
                            .background(Theme.accent.opacity(0.10), in: Capsule())
                            .overlay(Capsule().strokeBorder(Theme.accent.opacity(0.2)))
                        }
                        .buttonStyle(.plain)
                        .help("Use the topic “\(topic.label)”")
                    }
                }
            }
            .animation(.easeOut(duration: 0.15), value: suggestions)
        }
    }
}
