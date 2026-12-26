import CoreImage
import SwiftUI

struct Timeline: View {
    @ObservedObject var editor: Editor
    @State private var leadingShift = 0.0
    @State private var trailingShift = 0.0

    var body: some View {
        GeometryReader { proxy in
            let width = proxy.size.width
            let scale = width / editor.project.duration
            let height = min(92, proxy.size.height - 72)
            let start = editor.project.offset(editor.selected) * scale
            let end = start + editor.clip.length / editor.project.speed * scale
            let delta = (trailingShift - leadingShift) * editor.project.speed / scale
            VStack(spacing: 0) {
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
                        .offset(x: start + leadingShift - 8, y: 27)
                    handle(leading: false, scale: scale, height: height)
                        .offset(x: end + trailingShift - 22, y: 27)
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
                HStack(spacing: 7) {
                    if editor.project.clips.count > 1 {
                        IconButton(name: "chevron.left", label: "Previous clip", id: "clip.previous",
                                   enabled: editor.selected > 0, side: 28) { editor.select(editor.selected - 1) }
                    } else {
                        Image(systemName: "rectangle.stack").font(.caption)
                    }
                    Text("Clip \(editor.selected + 1) of \(editor.project.clips.count)")
                    Text("·")
                    Text(String(format: "%.2fs", (editor.clip.length + delta) / editor.project.speed))
                        .monospacedDigit().foregroundStyle(.white)
                    if editor.project.clips.count > 1 {
                        IconButton(name: "chevron.right", label: "Next clip", id: "clip.next",
                                   enabled: editor.selected + 1 < editor.project.clips.count, side: 28) { editor.select(editor.selected + 1) }
                    }
                    Spacer()
                    Button(action: editor.removeClip) {
                        Label("Delete", systemImage: "trash")
                            .frame(height: 36).contentShape(Rectangle())
                    }
                    .foregroundStyle(editor.project.clips.count > 1 ? .white : .white.opacity(0.32))
                    .disabled(editor.project.clips.count == 1)
                    .accessibilityIdentifier("clip.delete")
                }
                .font(.system(size: 13, weight: .medium))
                .foregroundStyle(Color.mist)
                .frame(maxHeight: .infinity)
            }
        }
        .padding(.horizontal, 18)
        .background(Color.graphite)
    }

    private func ruler(width: CGFloat) -> some View {
        let count = max(3, min(8, Int(width / 76)))
        return ZStack(alignment: .topLeading) {
            ForEach(0...count, id: \.self) { index in
                let seconds = editor.project.duration * Double(index) / Double(count)
                let label = String(format: seconds == seconds.rounded() ? "%.0fs" : "%.1fs", seconds)
                Text(label)
                    .font(.system(size: 10, weight: .medium, design: .monospaced))
                    .foregroundStyle(Color.mist)
                    .frame(width: 54, alignment: index == 0 ? .leading : (index == count ? .trailing : .center))
                    .offset(x: width * CGFloat(index) / CGFloat(count) - (index == 0 ? 0 : (index == count ? 54 : 27)), y: 7)
            }
            ForEach(0...(count * 8), id: \.self) { tick in
                Rectangle().fill(.white.opacity(0.29))
                    .frame(width: 1, height: tick.isMultiple(of: 4) ? 5 : 2)
                    .offset(x: width * CGFloat(tick) / CGFloat(count * 8), y: 22)
            }
        }
        .accessibilityHidden(true)
    }

    private func frames(clip: Clip, width: CGFloat, height: CGFloat) -> some View {
        let count = max(1, Int(ceil(width / 45)))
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
            .frame(width: 14, height: height + 4)
            .overlay(Capsule().fill(Color.ink).frame(width: 3, height: 20))
            .frame(width: 30)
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
