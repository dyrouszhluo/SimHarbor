import AVKit
import CoreImage
import SwiftUI

struct Tools: View {
    @ObservedObject var editor: Editor
    var body: some View {
        HStack(spacing: 0) {
            ForEach(Tool.allCases, id: \.self) { tool in
                let active = editor.tool == tool
                let enabled = tool != .split || editor.canSplit
                Button {
                    if tool == .split { editor.split(at: editor.head) }
                    else { editor.tool = tool }
                } label: {
                    VStack(spacing: 6) {
                        Image(systemName: tool.symbol)
                            .font(.system(size: 20, weight: .medium))
                            .frame(height: 23)
                        Text(tool.rawValue).font(.system(size: 13, weight: .medium))
                            .lineLimit(1).minimumScaleFactor(0.85)
                    }
                    .foregroundStyle(active ? Color.lime : .white.opacity(enabled ? 0.92 : 0.34))
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .contentShape(Rectangle())
                    .background(active ? Color.lime.opacity(0.13) : .clear, in: RoundedRectangle(cornerRadius: 14))
                }
                .accessibilityIdentifier("tool." + tool.rawValue.lowercased())
                .accessibilityAddTraits(active ? .isSelected : [])
                .disabled(!enabled)
            }
        }
    }
}

struct Inspector: View {
    @ObservedObject var editor: Editor
    private let speeds: [Double] = [0.5, 0.75, 1, 1.25, 1.5, 1.75, 2]

    var body: some View {
        GeometryReader { proxy in
            let compact = proxy.size.height < 125
            Group {
                switch editor.tool {
                case .trim, .split:
                    HStack(spacing: 12) {
                        trimPoint(leading: true, compact: compact)
                        trimPoint(leading: false, compact: compact)
                    }
                case .crop:
                    let twoRows = proxy.size.width < 336
                    let columns = Array(repeating: GridItem(.flexible(), spacing: 4), count: twoRows ? 3 : 6)
                    LazyVGrid(columns: columns, spacing: 4) {
                        ForEach(Aspect.allCases, id: \.self) { aspect in
                            let size = aspect.output(for: editor.source?.size ?? editor.size)
                            let ratio = size.width / size.height
                            let selected = editor.project.aspect == aspect
                            choice(title: aspect.rawValue, id: "crop." + aspect.identifier,
                                   active: selected, compact: twoRows, horizontalInset: 3) {
                                editor.change { $0.aspect = aspect }
                            } image: {
                                RoundedRectangle(cornerRadius: 3)
                                    .stroke(lineWidth: 2)
                                    .aspectRatio(ratio, contentMode: .fit)
                                    .frame(width: twoRows ? 18 : 28, height: twoRows ? 15 : 26)
                            }
                        }
                    }
                case .filter:
                    HStack(spacing: 7) {
                        ForEach(Look.allCases, id: \.self) { look in
                            let selected = editor.project.grade.look == look
                            choice(title: look.rawValue, id: "filter." + look.rawValue.lowercased(), active: selected) {
                                editor.change { $0.grade.look = look }
                            } image: {
                                Swatch(look: look, grade: editor.project.grade, image: editor.frames.dropFirst(editor.frames.count / 2).first)
                                    .frame(height: compact ? 34 : 54)
                            }
                        }
                    }
                case .adjust:
                    adjustments
                case .speed:
                    speedPicker(size: proxy.size)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .padding(.horizontal, 12)
    }

    private func speedPicker(size: CGSize) -> some View {
        let gap = min(4, (size.width - CGFloat(speeds.count * 44)) / CGFloat(speeds.count - 1))
        let singleRow = gap >= 2
        return VStack(spacing: singleRow && size.height >= 115 ? 16 : 10) {
            if singleRow || size.height >= 125 {
                HStack {
                    Text("Speed").font(.headline)
                    Spacer()
                    Text(timecode(editor.project.duration)).monospacedDigit().foregroundStyle(Color.mist)
                }
                .font(.subheadline)
            }
            if singleRow {
                speedRow(speeds[...], spacing: gap)
            } else {
                VStack(spacing: 4) {
                    speedRow(speeds.prefix(while: { $0 <= 1 }))
                    speedRow(speeds.drop(while: { $0 <= 1 }))
                }
            }
        }
    }

    private func speedRow(_ options: ArraySlice<Double>, spacing: CGFloat = 4) -> some View {
        HStack(spacing: spacing) {
            ForEach(options, id: \.self) { speed in
                let value = String(format: "%g", speed)
                let selected = editor.project.speed == speed
                Button { editor.change { $0.speed = speed } } label: {
                    Text(value + "×").font(.system(size: 14, weight: .semibold))
                        .lineLimit(1).minimumScaleFactor(0.8)
                        .frame(maxWidth: .infinity).frame(height: 44)
                        .foregroundStyle(selected ? Color.ink : .white)
                        .background(selected ? Color.lime : Color.raised, in: RoundedRectangle(cornerRadius: 10))
                }
                .accessibilityIdentifier("speed." + value + "x")
                .accessibilityAddTraits(selected ? .isSelected : [])
            }
        }
    }

    private func choice<Content: View>(title: String, id: String, active: Bool,
                                       compact: Bool = false, horizontalInset: CGFloat = 6, action: @escaping () -> Void,
                                       @ViewBuilder image: () -> Content) -> some View {
        Button(action: action) {
            VStack(spacing: compact ? 3 : 7) {
                image()
                Text(title).font(.system(size: 12, weight: .medium)).lineLimit(1).minimumScaleFactor(0.7)
            }
            .frame(maxWidth: .infinity)
            .padding(.horizontal, horizontalInset)
            .padding(.vertical, compact ? 0 : 6)
            .frame(height: compact ? 44 : nil)
            .foregroundStyle(active ? Color.lime : .white)
            .background(Color.raised, in: RoundedRectangle(cornerRadius: 10))
            .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(active ? Color.lime : .clear, lineWidth: 1.5))
        }
        .accessibilityIdentifier(id)
        .accessibilityAddTraits(active ? .isSelected : [])
    }

    private func trimPoint(leading: Bool, compact: Bool) -> some View {
        VStack(spacing: compact ? 6 : 14) {
            HStack(spacing: 5) {
                Text(leading ? "In" : "Out").foregroundStyle(Color.mist)
                Spacer(minLength: 0)
                Text(timecode(leading ? editor.clip.start : editor.clip.end)).monospacedDigit()
            }
            .font(.system(size: 14, weight: .semibold))
            HStack(spacing: 3) {
                ForEach([-0.5, 0.5], id: \.self) { delta in
                    let enabled = abs(editor.limit(leading: leading, delta: delta)) > 0.0001
                    Button { editor.trim(leading: leading, by: delta) } label: {
                        Text(delta < 0 ? "−0.5s" : "+0.5s")
                            .font(.system(size: 13, weight: .medium))
                            .frame(maxWidth: .infinity).frame(height: compact ? 34 : 40)
                            .background(.white.opacity(0.075), in: RoundedRectangle(cornerRadius: 7))
                            .foregroundStyle(.white.opacity(enabled ? 1 : 0.32))
                    }
                    .disabled(!enabled)
                    .accessibilityLabel((leading ? "In " : "Out ") + (delta < 0 ? "minus " : "plus ") + "half a second")
                    .accessibilityIdentifier("trim." + (leading ? "start." : "end.") + (delta < 0 ? "minus" : "plus"))
                }
            }
        }
        .padding(compact ? 8 : 12)
        .background(Color.raised, in: RoundedRectangle(cornerRadius: 13))
    }

    private var adjustments: some View {
        let value = editor.project.grade[keyPath: editor.parameter.key]
        let prefix = "adjust." + editor.parameter.rawValue.lowercased()
        return VStack(spacing: 10) {
            HStack(spacing: 6) {
                ForEach(Parameter.allCases, id: \.self) { parameter in
                    let active = editor.parameter == parameter
                    Button { editor.parameter = parameter } label: {
                        Text(parameter.rawValue)
                            .font(.system(size: 13, weight: .medium)).lineLimit(1).minimumScaleFactor(0.8)
                            .frame(maxWidth: .infinity).frame(height: 32)
                            .foregroundStyle(active ? Color.lime : Color.mist)
                            .background(active ? Color.raised : .clear, in: Capsule())
                    }
                    .accessibilityIdentifier("adjust." + parameter.rawValue.lowercased())
                }
            }
            HStack(spacing: 8) {
                IconButton(name: "minus.circle", label: "Decrease", id: prefix + ".minus", enabled: value > -100) {
                    setAmount(value - 10)
                }
                ValueSlider(value: value, update: setAmount)
                    .id(editor.parameter)
                    .accessibilityLabel(editor.parameter.rawValue)
                IconButton(name: "plus.circle", label: "Increase", id: prefix + ".plus", enabled: value < 100) {
                    setAmount(value + 10)
                }
                Text(String(format: "%+d", value))
                    .font(.system(size: 14, weight: .medium, design: .monospaced)).frame(width: 41)
                    .accessibilityIdentifier(prefix + ".value")
            }
        }
    }

    private func setAmount(_ amount: Int) {
        editor.change { $0.grade[keyPath: editor.parameter.key] = min(100, max(-100, amount)) }
    }
}

private struct ValueSlider: View {
    let value: Int
    let update: (Int) -> Void
    @State private var draft: Double?
    var body: some View {
        Slider(value: Binding(get: { draft ?? Double(value) }, set: { draft = $0 }), in: -100...100, step: 1) { editing in
            if !editing, let draft { update(Int(draft)); self.draft = nil }
        }
    }
}

private struct Swatch: View {
    let look: Look
    let grade: Grade
    let image: UIImage?
    @State private var thumbnail: UIImage?

    var body: some View {
        GeometryReader { geometry in
            if let thumbnail {
                Image(uiImage: thumbnail).resizable().scaledToFill()
                    .frame(width: geometry.size.width, height: geometry.size.height)
                    .clipShape(RoundedRectangle(cornerRadius: 6))
            }
        }
        .task(id: image) {
            var choice = grade
            choice.look = look
            guard let image, let frame = CIImage(image: image),
                  let result = Grade.context.createCGImage(choice.apply(frame), from: frame.extent) else { return }
            thumbnail = UIImage(cgImage: result)
        }
    }
}

struct ExportView: View {
    @ObservedObject var editor: Editor
    @State private var preview = AVPlayer()

    var body: some View {
        VStack(spacing: 18) {
            HStack {
                Text(editor.exported == nil ? "Exporting…" : "Video ready").font(.title2.bold())
                Spacer()
                Button(editor.exported == nil ? "Cancel" : "Done", action: editor.cancelExport)
                    .font(.headline).disabled(editor.saving)
                    .accessibilityIdentifier(editor.exported == nil ? "export.cancel" : "export.done")
            }
            if let file = editor.exported {
                VideoPlayer(player: preview)
                    .clipShape(RoundedRectangle(cornerRadius: 14))
                    .onAppear { preview.replaceCurrentItem(with: AVPlayerItem(url: file)) }
                    .onDisappear { preview.pause() }
                Text(verbatim: "Cutleaf.mp4   ·   \(Int(editor.size.width)) × \(Int(editor.size.height))   ·   \(timecode(editor.project.duration))")
                    .foregroundStyle(Color.mist).font(.footnote.monospacedDigit())
                    .accessibilityIdentifier("export.summary")
                HStack {
                    ShareLink(item: file) {
                        Label("Share", systemImage: "square.and.arrow.up").frame(maxWidth: .infinity)
                    }.buttonStyle(.bordered).accessibilityIdentifier("export.share")
                    Button(action: editor.save) {
                        Label(editor.saved ? "Saved" : "Save video", systemImage: editor.saved ? "checkmark" : "arrow.down.to.line")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent).foregroundStyle(Color.ink).disabled(editor.saving || editor.saved)
                    .accessibilityIdentifier("export.save")
                }
                .controlSize(.large)
                if let message = editor.errorMessage { Text(message).font(.footnote) }
            } else {
                Spacer()
                Text(editor.exportProgress.formatted(.percent.precision(.fractionLength(0))))
                    .font(.system(size: 54, weight: .semibold, design: .rounded)).monospacedDigit()
                ProgressView(value: editor.exportProgress)
                Text("MP4  ·  H.264  ·  30 fps").foregroundStyle(.secondary)
                Spacer()
            }
        }
        .padding(24)
    }
}
