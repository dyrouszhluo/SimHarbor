import SwiftUI

struct ContentView: View {
    @State private var count = 0

    var body: some View {
        VStack(spacing: 16) {
            Text("__NAME__")
                .font(.title)
                .accessibilityIdentifier("greeting")
            Text("已点击 \(count) 次")
                .accessibilityIdentifier("count-\(count)")
            Button("点一下") { count += 1 }
                .buttonStyle(.borderedProminent)
                .accessibilityIdentifier("increment")
        }
        .padding()
    }
}
