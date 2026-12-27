import AVKit
import PhotosUI
import SwiftUI

extension Color {
    static let ink = Color(red: 0.046, green: 0.050, blue: 0.055)
    static let graphite = Color(red: 0.092, green: 0.097, blue: 0.106)
    static let raised = Color(red: 0.145, green: 0.149, blue: 0.16)
    static let lime = Color(red: 214/255, green: 251/255, blue: 98/255)
    static let mist = Color(white: 0.69)
}

@main
struct CutleafApp: App {
    @StateObject private var editor = Editor()

    var body: some Scene {
        WindowGroup {
            Workspace(editor: editor)
                #if DEBUG && targetEnvironment(simulator)
                .modifier(MotionLab.Overlay(lab: editor.motionLab))
                #endif
                .preferredColorScheme(.dark)
                .tint(Color.lime)
        }
    }
}

struct LeafMark: Shape {
    func path(in rect: CGRect) -> Path {
        var shape = Path()
        shape.move(to: CGPoint(x: 0.08, y: 0.81))
        shape.addCurve(to: CGPoint(x: 0.96, y: 0.06),
                       control1: CGPoint(x: -0.03, y: 0.11), control2: CGPoint(x: 0.46, y: 0.12))
        shape.addLine(to: CGPoint(x: 0.08, y: 0.81))
        shape.move(to: CGPoint(x: 0.18, y: 0.94))
        shape.addLine(to: CGPoint(x: 0.98, y: 0.18))
        shape.addCurve(to: CGPoint(x: 0.18, y: 0.94),
                       control1: CGPoint(x: 0.89, y: 0.79), control2: CGPoint(x: 0.75, y: 0.99))
        return shape.applying(CGAffineTransform(scaleX: rect.width, y: rect.height))
    }
}

struct IconButton: View {
    let name: String
    let label: String
    let id: String
    var enabled = true
    var side: CGFloat = 38
    let action: () -> Void
    var body: some View {
        Button(action: action) {
            Image(systemName: name).font(.system(size: 17, weight: .medium))
                .frame(width: side, height: side).contentShape(Rectangle())
        }
        .foregroundStyle(enabled ? .white : .white.opacity(0.3))
        .disabled(!enabled)
        .accessibilityLabel(label).accessibilityIdentifier(id)
    }
}

private struct Workspace: View {
    @ObservedObject var editor: Editor
    @State private var pickerItem: PhotosPickerItem?
    @State private var expanded = false
    @State private var confirmImport = false
    @Environment(\.scenePhase) private var phase

    var body: some View {
        layout
        .background(Color.ink.ignoresSafeArea())
        .onChange(of: phase) { if phase != .active { editor.pause() } }
        .onChange(of: pickerItem) {
            guard let pickerItem else { return }
            if editor.canUndo || editor.canRedo { confirmImport = true }
            else { editor.importMovie(pickerItem); self.pickerItem = nil }
        }
        .confirmationDialog("Replace this edit?", isPresented: $confirmImport, titleVisibility: .visible) {
            Button("Replace video", role: .destructive) {
                if let pickerItem { editor.importMovie(pickerItem); self.pickerItem = nil }
            }
            Button("Cancel", role: .cancel) { pickerItem = nil }
        } message: { Text("Your current cuts and adjustments will be cleared.") }
        .fullScreenCover(isPresented: $expanded) {
            ZStack(alignment: .topTrailing) {
                Color.black.ignoresSafeArea()
                monitor(height: nil)
                IconButton(name: "xmark.circle.fill", label: "Close", id: "player.close") { expanded = false }
                    .padding()
            }
        }
        .sheet(isPresented: $editor.showExport, onDismiss: editor.cancelExport) {
            ExportView(editor: editor)
                .presentationBackground(Color.graphite)
                .presentationDragIndicator(.visible)
                .interactiveDismissDisabled(editor.exported == nil || editor.saving)
        }
        .alert("Cutleaf", isPresented: Binding(get: {
            editor.errorMessage != nil && !editor.showExport
        }, set: { if !$0 { editor.errorMessage = nil } })) {
            Button("OK") {}
        } message: { Text(editor.errorMessage ?? "") }
    }

    private var layout: some View {
        GeometryReader { geometry in
            let size = geometry.size
            let wide = size.width > size.height * 1.12
            let header: CGFloat = size.height < 620 ? 46 : 60
            let available = size.height - header
            VStack(spacing: 0) {
                navigation.frame(height: header)
                if wide && size.width > 900 && available > 540 {
                    let timelineHeight = min(236, available * 0.32)
                    HStack(spacing: 10) {
                        monitor(height: available - timelineHeight - 54)
                        VStack(spacing: 0) {
                            Tools(editor: editor).frame(height: 74)
                            Inspector(editor: editor)
                                .background(Color.graphite, in: RoundedRectangle(cornerRadius: 14))
                        }
                        .disabled(editor.loading || editor.source == nil)
                        .padding(.trailing, 14)
                        .frame(width: min(490, size.width * 0.4))
                    }
                    Timeline(editor: editor).frame(height: timelineHeight)
                        .disabled(editor.loading || editor.source == nil)
                } else if wide {
                    HStack(spacing: 10) {
                        monitor(height: max(100, available - 60))
                        controls(height: available)
                            .frame(width: min(570, size.width * 0.5))
                    }
                } else {
                    let height = min((size.width - 24) * 9 / 16, available * 0.37)
                    monitor(height: height)
                    controls(height: available - height - 54)
                }
            }
            .buttonStyle(.plain)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        }
    }

    private var navigation: some View {
        HStack(spacing: 0) {
            HStack(spacing: 5) {
                LeafMark().fill(Color.lime).frame(width: 26, height: 26)
                Text("Cutleaf").font(.system(size: 23, weight: .bold)).tracking(-0.9)
            }
            .lineLimit(1).minimumScaleFactor(0.75)
            Spacer(minLength: 4)
            IconButton(name: "arrow.uturn.backward", label: "Undo", id: "edit.undo",
                       enabled: editor.canUndo && !editor.loading, side: 34, action: editor.undo)
            IconButton(name: "arrow.uturn.forward", label: "Redo", id: "edit.redo",
                       enabled: editor.canRedo && !editor.loading, side: 34, action: editor.redo)
            PhotosPicker(selection: $pickerItem, matching: .videos, preferredItemEncoding: .current) {
                Image(systemName: "plus.rectangle.on.rectangle")
                    .font(.system(size: 18, weight: .medium)).frame(width: 38, height: 40)
            }
            .accessibilityLabel("Import video")
            .accessibilityHint("Replaces the current edit")
            .accessibilityIdentifier("media.import")
            Button(action: editor.export) {
                HStack(spacing: 5) {
                    Text("Export")
                    Image(systemName: "arrow.up.right").font(.system(size: 12, weight: .bold))
                }
                .font(.system(size: 14, weight: .semibold)).foregroundStyle(Color.ink)
                .padding(.horizontal, 14).frame(height: 34)
                .background(Color.lime, in: Capsule())
            }
            .accessibilityIdentifier("edit.export")
            .disabled(editor.source == nil || editor.loading || editor.showExport || editor.saving)
            .padding(.leading, 8)
        }
        .padding(.horizontal, 16)
    }

    private func monitor(height: CGFloat?) -> some View {
        VStack(spacing: 0) {
            ZStack {
                Color.black
                Surface(player: editor.player)
                if editor.loading {
                    VStack(spacing: 12) {
                        ProgressView().tint(Color.lime)
                        if editor.source != nil {
                            Button("Cancel import", action: editor.cancelImport).font(.subheadline.bold())
                                .accessibilityIdentifier("media.cancel")
                        }
                    }
                    .padding(16).background(.black.opacity(0.75), in: RoundedRectangle(cornerRadius: 14))
                }
            }
            .frame(height: height)
            .clipShape(RoundedRectangle(cornerRadius: expanded ? 0 : 12))
            .padding(.horizontal, expanded ? 0 : 12)
            ZStack {
                HStack(spacing: 3) {
                    Text(timecode(editor.head)).foregroundStyle(Color.lime).accessibilityIdentifier("time.current")
                    Text("/").foregroundStyle(.secondary)
                    Text(timecode(editor.project.duration)).foregroundStyle(Color.mist)
                        .accessibilityLabel(timecode(editor.project.duration))
                        .accessibilityIdentifier("time.duration")
                    Spacer()
                    IconButton(name: editor.project.muted ? "speaker.slash.fill" : "speaker.wave.2.fill",
                               label: editor.project.muted ? "Unmute" : "Mute", id: "player.mute",
                               enabled: !editor.loading && editor.source?.audio != nil) { editor.change { $0.muted.toggle() } }
                    IconButton(name: expanded ? "arrow.down.right.and.arrow.up.left" : "arrow.up.left.and.arrow.down.right",
                               label: expanded ? "Collapse" : "Full screen", id: "player.expand") { expanded.toggle() }
                }
                .font(.system(size: 12, weight: .medium, design: .monospaced))
                .lineLimit(1).minimumScaleFactor(0.65)
                Button(action: editor.toggle) {
                    Image(systemName: editor.playing ? "pause.fill" : "play.fill")
                        .font(.system(size: 20, weight: .bold)).foregroundStyle(.white)
                        .frame(width: 48, height: 44).contentShape(Rectangle())
                }
                .disabled(editor.loading || editor.source == nil)
                .accessibilityLabel(editor.playing ? "Pause" : "Play").accessibilityIdentifier("player.play")
            }
            .padding(.leading, 17).padding(.trailing, 10).frame(height: 54)
        }
    }

    @ViewBuilder
    private func controls(height: CGFloat) -> some View {
        let tight = height < 335
        let timelineHeight = min(222, max(124, height * 0.44))
        let toolsHeight: CGFloat = tight ? 55 : 72
        let panelHeight = max(94, height - timelineHeight - toolsHeight)
        let content = VStack(spacing: 0) {
            Timeline(editor: editor)
                .frame(height: timelineHeight)
            Tools(editor: editor).frame(height: toolsHeight)
            Inspector(editor: editor).frame(height: panelHeight)
                .background(Color.graphite.ignoresSafeArea(edges: .bottom))
        }
        .disabled(editor.loading || editor.source == nil)
        if height < timelineHeight + toolsHeight + 94 {
            ScrollView { content }
        } else {
            content
        }
    }
}

private final class PlayerSurface: UIView {
    override class var layerClass: AnyClass { AVPlayerLayer.self }
}

private struct Surface: UIViewRepresentable {
    let player: AVPlayer
    func makeUIView(context: Context) -> PlayerSurface {
        let view = PlayerSurface()
        (view.layer as? AVPlayerLayer)?.player = player
        return view
    }
    func updateUIView(_ view: PlayerSurface, context: Context) {
        (view.layer as? AVPlayerLayer)?.player = player
    }
}
