import SwiftUI

@main
struct BeaconApp: App {
    @StateObject private var model = HarborStore()

    var body: some Scene {
        WindowGroup {
            Coast(model: model)
                .onOpenURL { url in
                    if let page = url.host, ["journal", "coast"].contains(page) {
                        model.route = page
                    }
                }
        }
    }
}

struct Coast: View {
    @ObservedObject var model: HarborStore
    @Environment(\.colorScheme) var theme
    @FocusState private var editing: Bool
    private let accent = Color(red: 0.89, green: 0.26, blue: 0.10)
    private var paper: Color { theme == .dark ? Color(white: 0.095) : Color(red: 0.985, green: 0.974, blue: 0.95) }

    var body: some View {
        ZStack {
            paper.ignoresSafeArea()
            VStack(spacing: 0) {
                HStack {
                    Image(systemName: "water.waves").foregroundStyle(accent).accessibilityHidden(true)
                    Text("Beacon").font(.title2.bold())
                    Spacer()
                    if let alias = model.alias {
                        Text(alias.capitalized).font(.subheadline.weight(.medium))
                    }
                    Button { model.route = model.route == "journal" ? "coast" : "journal" } label: {
                        Image(systemName: model.route == "journal" ? "xmark" : "book.closed")
                            .font(.system(size: 17, weight: .medium))
                            .frame(width: 42, height: 42).background(.primary.opacity(0.06), in: Circle())
                    }.accessibilityLabel(model.route == "journal" ? "Close journal" : "Open journal")
                        .accessibilityIdentifier("journal.toggle")
                }.padding(.vertical, 12)
                ScrollView(showsIndicators: false) {
                    if model.route == "journal" { journal } else { coast }
                }.scrollDismissesKeyboard(.interactively)
            }
            .foregroundStyle(theme == .dark ? .white : Color(red: 0.08, green: 0.16, blue: 0.20))
            .padding(.horizontal, 23)
            .frame(maxWidth: 560)
        }.buttonStyle(.plain)
    }

    private var coast: some View {
        VStack(alignment: .leading, spacing: 20) {
            ZStack(alignment: .bottomLeading) {
                Postcard().frame(height: 306).clipShape(RoundedRectangle(cornerRadius: 25))
                VStack(alignment: .leading, spacing: 5) {
                    Text("01   /   CALIFORNIA").font(.caption2.bold()).tracking(1.5)
                    Text("Point Reyes").font(.system(size: 35, weight: .semibold, design: .serif))
                        .accessibilityIdentifier("place.title")
                }.foregroundStyle(.white).padding(22)
            }
            VStack(alignment: .leading, spacing: 9) {
                HStack {
                    Text("At the cape").font(.title2.bold())
                    Spacer()
                    Button { model.refresh() } label: {
                        Image(systemName: "arrow.clockwise").font(.system(size: 16, weight: .semibold))
                            .frame(width: 40, height: 40)
                    }.accessibilityIdentifier("forecast.refresh").accessibilityLabel("Refresh forecast")
                }
                if model.forecast == "clear" {
                    HStack(spacing: 10) {
                        metric("sun.max", "16°C", "Clear")
                        metric("wind", "12 kn", "North")
                        metric("water.waves", "1.2 m", "Swell")
                    }
                } else {
                    Label(model.forecast == "timeout" ? "Forecast timed out" : "Forecast unavailable",
                          systemImage: "exclamationmark.circle")
                        .foregroundStyle(accent).frame(maxWidth: .infinity, minHeight: 100)
                        .background(accent.opacity(0.08), in: RoundedRectangle(cornerRadius: 16))
                        .accessibilityIdentifier("forecast.error")
                }
            }
            Button { model.setSaved(!model.saved) } label: {
                Label(model.saved ? "Saved to journal" : "Save to journal", systemImage: model.saved ? "checkmark" : "bookmark")
                    .font(.headline).foregroundStyle(.white)
                    .frame(maxWidth: .infinity, minHeight: 56)
                    .background(model.saved ? Color(red: 0.1, green: 0.4, blue: 0.39) : accent,
                                in: RoundedRectangle(cornerRadius: 17))
            }.accessibilityIdentifier("place.save")
            HStack {
                Spacer()
                Text("38°00′ N    ·    123°01′ W").font(.caption.monospaced()).foregroundStyle(.secondary)
                Spacer()
            }
        }.padding(.vertical, 8)
    }

    private func metric(_ icon: String, _ value: String, _ title: String) -> some View {
        VStack(spacing: 6) {
            Image(systemName: icon).foregroundStyle(accent).font(.title3).accessibilityHidden(true)
            Text(value).font(.headline)
            Text(title).font(.caption).foregroundStyle(.secondary)
                .accessibilityIdentifier("forecast." + title.lowercased())
        }.padding(.vertical, 15).frame(maxWidth: .infinity)
            .background(theme == .dark ? Color.white.opacity(0.075) : .white, in: RoundedRectangle(cornerRadius: 17))
    }

    private var journal: some View {
        VStack(alignment: .leading, spacing: 18) {
            Text("Journal").font(.system(size: 36, weight: .bold, design: .serif)).accessibilityIdentifier("journal.title")
            if model.saved {
                HStack(spacing: 14) {
                    Postcard().frame(width: 80, height: 80).clipShape(RoundedRectangle(cornerRadius: 15))
                    VStack(alignment: .leading, spacing: 6) {
                        Text("Point Reyes").font(.headline).accessibilityIdentifier("journal.saved")
                        Text("California").foregroundStyle(.secondary)
                    }
                }
            } else {
                Text("No saved places yet.").accessibilityIdentifier("journal.empty")
            }
            Divider()
            Text("Field notes").font(.headline)
            TextField("Write a note", text: $model.note).focused($editing).onSubmit { editing = false }
                .padding(16).background(.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 15))
                .accessibilityLabel("Field notes").accessibilityIdentifier("journal.note")
            if !model.note.isEmpty {
                Text(model.note).textSelection(.enabled).accessibilityIdentifier("journal.preview")
            }
        }.frame(maxWidth: .infinity, alignment: .leading).padding(.top, 12)
    }
}
