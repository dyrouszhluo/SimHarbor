import SwiftUI
import StoreKit

// Kept inert outside the hosted XCTest. Only a local SKTestSession starts a product lookup.
@MainActor
final class Store: ObservableObject {
    enum Issue: Error { case missingProduct, unverified, notLocal, unexpectedResult }
    static let shared = Store()
    @Published private(set) var product: Product?
    @Published private(set) var unlocked = false
    @Published private(set) var status = "Run the StoreKit tests to begin"
    @Published private(set) var title = "Storefront"

    func load(identifier: String) async throws {
        product = nil
        unlocked = false
        status = "Checking the catalog"
        let products = try await Product.products(for: [identifier])
        guard let offer = products.first, offer.id == identifier, offer.type == .nonConsumable else {
            throw Issue.missingProduct
        }
        product = offer
        title = offer.displayName
        status = "Available in the test store"
    }

    private func verified(_ result: VerificationResult<StoreKit.Transaction>) throws -> StoreKit.Transaction {
        guard case .verified(let transaction) = result else { throw Issue.unverified }
        guard transaction.environment == .xcode, transaction.productID == product?.id else { throw Issue.notLocal }
        return transaction
    }

    func listen() -> Task<Void, Never> {
        Task {
            for await update in StoreKit.Transaction.updates {
                guard !Task.isCancelled else { break }
                guard let transaction = try? verified(update) else { continue }
                unlocked = transaction.revocationDate == nil
                status = unlocked ? "Purchase approved" : "Purchase refunded"
                await transaction.finish()
            }
        }
    }

    func purchase() async throws -> StoreKit.Transaction? {
        guard let product else { throw Issue.missingProduct }
        do {
            switch try await product.purchase() {
            case .success(let result):
                let transaction = try verified(result)
                guard transaction.revocationDate == nil else { throw Issue.unexpectedResult }
                unlocked = true
                status = "Purchase verified"
                await transaction.finish()
                return transaction
            case .pending:
                status = "Awaiting approval"
                return nil
            case .userCancelled:
                status = "Purchase cancelled"
                return nil
            @unknown default: throw Issue.unexpectedResult
            }
        } catch {
            status = "Purchase failed"
            throw error
        }
    }

    func restore() async throws {
        guard let product else { throw Issue.missingProduct }
        var active = false
        for await entitlement in StoreKit.Transaction.currentEntitlements {
            guard entitlement.unsafePayloadValue.productID == product.id else { continue }
            let transaction = try verified(entitlement)
            active = transaction.revocationDate == nil
        }
        unlocked = active
        status = active ? "Access restored" : "No active entitlement"
    }

    func checkRefund() async throws -> Bool {
        guard let product, let latest = await StoreKit.Transaction.latest(for: product.id) else { return false }
        let transaction = try verified(latest)
        guard transaction.revocationDate != nil else { return false }
        try await restore()
        guard !unlocked else { return false }
        status = "Purchase refunded"
        return true
    }
}

@main
struct StorefrontApp: App {
    var body: some Scene {
        WindowGroup { Pass(store: Store.shared) }
    }
}

struct Pass: View {
    @ObservedObject var store: Store
    var body: some View {
        ZStack {
            Color(red: 0.96, green: 0.95, blue: 0.92).ignoresSafeArea()
            VStack(alignment: .leading, spacing: 26) {
                Label("Storefront", systemImage: "storefront.fill").font(.title2.bold())
                VStack(alignment: .leading, spacing: 20) {
                    HStack {
                        Image(systemName: "map.fill").font(.largeTitle)
                        Spacer()
                        Text("LOCAL  /  XCODE").font(.caption.monospaced().bold())
                    }
                    Text(store.title).font(.largeTitle.bold())
                    Text(store.product?.description ?? "A local in-app purchase test")
                    Divider().overlay(.white.opacity(0.6))
                    HStack {
                        Text(store.product?.displayPrice ?? "—").font(.title2.bold())
                        Spacer()
                        Label(store.unlocked ? "Active" : "Locked", systemImage: store.unlocked ? "checkmark.circle.fill" : "lock.fill")
                            .font(.subheadline.bold())
                    }
                }
                .foregroundStyle(.white).padding(28)
                .background(Color(red: 0.06, green: 0.29, blue: 0.28), in: RoundedRectangle(cornerRadius: 26))
                Label(store.status, systemImage: "receipt").font(.headline)
                Text("StoreKit Testing  ·  No charge").font(.footnote).foregroundStyle(.secondary)
            }
            .foregroundStyle(Color(red: 0.06, green: 0.19, blue: 0.18)).frame(maxWidth: 500).padding(24)
        }
        .preferredColorScheme(.light)
    }
}
