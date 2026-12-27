import AVFoundation
import CoreImage
import PhotosUI
import SwiftUI

struct Timeline: View {
    @ObservedObject var editor: Editor
    @Binding var pickerItem: PhotosPickerItem?
    @State private var leadingShift = 0.0
    @State private var trailingShift = 0.0

    var body: some View {
        GeometryReader { proxy in
            let width = proxy.size.width
            let scale = width / editor.project.duration
            let height = min(92, proxy.size.height - 90)
            let start = editor.project.offset(editor.selected) * scale
            let end = start + editor.clip.length / editor.project.speed * scale
            let delta = (trailingShift - leadingShift) * editor.project.speed / scale
            VStack(spacing: 0) {
                clipHeader(delta: delta)
                ZStack(alignment: .topLeading) {
                    ruler(width: width)
                    ZStack(alignment: .leading) {
                        ForEach(editor.project.clips.indices, id: \.self) { index in
                            let clip = editor.project.clips[index]
                            let length = clip.length / editor.project.speed * scale
                            let offset = editor.project.offset(index) * scale
                            Button { editor.select(index) } label: {
                                frames(clip: clip, width: length, height: height)
                                    .opacity(index == editor.selected ? 1 : 0.58)
                            }
                            .accessibilityLabel("Clip \(index + 1), \(timecode(clip.length / editor.project.speed))")
                            .accessibilityIdentifier("clip.\(index)")
                            .offset(x: offset)
                        }
                    }
                    .frame(width: width, height: height, alignment: .leading)
                    .highPriorityGesture(seekGesture(scale, minimum: 5))
                    .offset(y: 29)
                    RoundedRectangle(cornerRadius: 7)
                        .strokeBorder(Color.lime, lineWidth: 2)
                        .frame(width: max(2, end - start + trailingShift - leadingShift), height: height + 4)
                        .offset(x: start + leadingShift, y: 27)
                        .allowsHitTesting(false)
                    handle(leading: true, scale: scale, height: height)
                        .offset(x: start + leadingShift - 17, y: 27)
                    handle(leading: false, scale: scale, height: height)
                        .offset(x: end + trailingShift - 27, y: 27)
                    VStack(spacing: -1) {
                        RoundedRectangle(cornerRadius: 2).frame(width: 11, height: 7)
                        Rectangle().frame(width: 2, height: height + 13)
                    }
                    .foregroundStyle(.white)
                    .shadow(color: .black.opacity(0.55), radius: 2)
                    .offset(x: editor.head * scale - 5.5, y: 20)
                    .allowsHitTesting(false)
                    Color.clear.frame(width: width, height: 26)
                        .contentShape(Rectangle()).gesture(seekGesture(scale, minimum: 0))
                        .accessibilityElement()
                        .accessibilityLabel("Timeline")
                        .accessibilityValue(timecode(editor.head))
                        .accessibilityAdjustableAction { direction in
                            editor.seek(editor.head + (direction == .increment ? 0.1 : -0.1))
                        }
                }
                .frame(width: width, height: height + 34, alignment: .topLeading)
                .disabled(editor.loading || editor.source == nil)
            }
            .frame(width: width, height: proxy.size.height)
        }
        .padding(.horizontal, 14)
        .background(Color.graphite, in: RoundedRectangle(cornerRadius: 18))
    }

    private func clipHeader(delta: Double) -> some View {
        let count = editor.project.clips.count
        return HStack(spacing: 0) {
            PhotosPicker(selection: $pickerItem, matching: .videos, preferredItemEncoding: .current) {
                Image(systemName: "plus.rectangle.on.rectangle")
                    .font(.system(size: 16, weight: .medium)).foregroundStyle(Color.mist)
                    .frame(width: 44, height: 44).contentShape(Rectangle())
            }
            .accessibilityLabel("Import video")
            .accessibilityHint("Replaces the current edit")
            .accessibilityIdentifier("media.import")
            HStack(spacing: 8) {
                Text("Clip \(editor.selected + 1) of \(count)").fontWeight(.medium).layoutPriority(1)
                Text("·").foregroundStyle(Color.mist)
                if count > 1 || delta != 0 {
                    Text(String(format: "%.2fs", (editor.clip.length + delta) / editor.project.speed))
                        .monospacedDigit().foregroundStyle(Color.mist)
                } else if let url = editor.source?.asset.url {
                    Text(url.deletingLastPathComponent() == MovieFile.staging ? "Imported video" : url.lastPathComponent)
                        .foregroundStyle(Color.mist)
                }
            }
            .font(.system(size: 15)).lineLimit(1).minimumScaleFactor(0.75)
            Spacer(minLength: 0)
            Group {
                if count > 1 {
                    IconButton(name: "chevron.left", label: "Previous clip", id: "clip.previous",
                               enabled: editor.selected > 0) { editor.select(editor.selected - 1) }
                    IconButton(name: "chevron.right", label: "Next clip", id: "clip.next",
                               enabled: editor.selected + 1 < count) { editor.select(editor.selected + 1) }
                }
                IconButton(name: "trash", label: "Delete", id: "clip.delete", enabled: count > 1, action: editor.removeClip)
            }
            .disabled(editor.loading || editor.source == nil)
        }
        .padding(.leading, -10)
    }

    private func ruler(width: CGFloat) -> some View {
        let count = max(3, min(8, Int(width / 76)))
        return HStack(spacing: 0) {
            ForEach(0...count, id: \.self) { index in
                if index > 0 {
                    ForEach(0..<3) { _ in
                        Circle().fill(.white.opacity(0.42)).frame(width: 1.5, height: 1.5)
                            .frame(maxWidth: .infinity)
                    }
                }
                let seconds = editor.project.duration * Double(index) / Double(count)
                let label = String(format: seconds == seconds.rounded() ? "%.0fs" : "%.1fs", seconds)
                Text(label)
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(Color.mist)
                    .lineLimit(1).minimumScaleFactor(0.75).layoutPriority(1)
            }
        }
        .frame(width: width, height: 20)
        .accessibilityHidden(true)
    }

    private func frames(clip: Clip, width: CGFloat, height: CGFloat) -> some View {
        let count = max(1, Int((width / 58).rounded()))
        let total = editor.source?.videoRange.duration.seconds ?? 8
        return HStack(spacing: 0) {
            if !editor.frames.isEmpty {
                ForEach(0..<count, id: \.self) { frame in
                    let time = clip.start + clip.length * (Double(frame) + 0.5) / Double(count)
                    let index = min(editor.frames.count - 1, Int(time / total * Double(editor.frames.count)))
                    FilmstripTile(image: editor.frames[index], grade: editor.project.grade)
                        .id(ObjectIdentifier(editor.frames[index]))
                        .frame(width: width / CGFloat(count), height: height)
                        .clipped()
                }
            }
        }
        .frame(width: width, height: height)
        .background(Color.raised)
        .clipShape(RoundedRectangle(cornerRadius: 6))
        .contentShape(Rectangle())
    }

    private func seekGesture(_ scale: CGFloat, minimum: CGFloat) -> some Gesture {
        DragGesture(minimumDistance: minimum)
            .onChanged { editor.seek($0.location.x / scale) }
            .onEnded { editor.seek($0.location.x / scale) }
    }

    private func handle(leading: Bool, scale: CGFloat, height: CGFloat) -> some View {
        RoundedRectangle(cornerRadius: 6)
            .fill(Color.lime)
            .frame(width: 10, height: height + 4)
            .overlay(Capsule().fill(Color.ink).frame(width: 3, height: 20))
            .frame(width: 44)
            .contentShape(Rectangle())
            .gesture(DragGesture(minimumDistance: 2, coordinateSpace: .global)
                .onChanged { move in
                    editor.pause()
                    let points = scale / editor.project.speed
                    let shift = editor.limit(leading: leading, delta: move.translation.width / points) * points
                    if leading { leadingShift = shift } else { trailingShift = shift }
                }
                .onEnded { _ in
                    editor.trim(leading: leading, by: (leading ? leadingShift : trailingShift) * editor.project.speed / scale)
                    leadingShift = 0
                    trailingShift = 0
                })
            .accessibilityHidden(true)
    }
}

private struct FilmstripTile: View {
    let image: UIImage
    let grade: Grade
    @State private var adjusted: UIImage?

    var body: some View {
        Image(uiImage: adjusted ?? image)
            .resizable().scaledToFill()
            .task(id: grade) {
                guard grade != Grade(), let source = CIImage(image: image),
                      let frame = Grade.context.createCGImage(grade.apply(source), from: source.extent) else {
                    adjusted = nil
                    return
                }
                adjusted = UIImage(cgImage: frame)
            }
    }
}
