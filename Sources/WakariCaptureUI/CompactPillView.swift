import SwiftUI
import WakariCore

/// The small floating control shown while dictating with the main window closed:
/// recording pill, the last words heard, and a button to open the full window.
public struct CompactPillView: View {
    @ObservedObject var model: CaptureModel
    @ObservedObject var state: AppViewState
    var expand: () -> Void

    public init(model: CaptureModel, state: AppViewState, expand: @escaping () -> Void) {
        self.model = model
        self.state = state
        self.expand = expand
    }

    public var body: some View {
        HStack(spacing: 10) {
            RecordPill(model: model, hotkeyLabel: state.hotkeyLabel, compact: true)
            Text(caption)
                .font(.system(size: 13))
                .foregroundStyle(.secondary)
                .lineLimit(1)
                .truncationMode(.head)
                .frame(maxWidth: .infinity, alignment: .leading)
            Button(action: expand) {
                Image(systemName: "arrow.up.left.and.arrow.down.right")
                    .font(.system(size: 12, weight: .semibold))
                    .frame(width: 26, height: 26)
                    .background(Color.primary.opacity(0.07), in: Circle())
            }
            .buttonStyle(.plain)
            .help("Open Wakari to add notes and attachments")
        }
        .padding(.leading, 6)
        .padding(.trailing, 8)
        .padding(.vertical, 6)
        .background(.regularMaterial, in: Capsule())
        .overlay(Capsule().strokeBorder(Color.primary.opacity(0.08)))
        .shadow(color: .black.opacity(0.18), radius: 14, y: 6)
        .padding(14) // room for the shadow inside the transparent window
        .onTapGesture(count: 2, perform: expand)
    }

    private var caption: String {
        switch model.phase {
        case .starting: return "Starting…"
        case .finishing: return "Saving…"
        case .idle:
            if model.lastSaved != nil { return "Saved to your inbox" }
            return model.errorMessage ?? "Ready"
        case .recording:
            let text = model.snapshot.combined
            return text.isEmpty ? "Listening…" : text
        }
    }
}
