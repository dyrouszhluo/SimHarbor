import XCTest
import StoreKit
import StoreKitTest
import UIKit
@testable import Storefront

@MainActor
final class StorefrontTests: XCTestCase {
    struct Catalog: Decodable {
        struct Offer: Decodable { let productID: String; let displayPrice: String }
        let products: [Offer]
    }

    private func capture(_ name: String) throws {
        let window = try XCTUnwrap(UIApplication.shared.connectedScenes
            .compactMap { ($0 as? UIWindowScene)?.keyWindow }.first)
        let renderer = UIGraphicsImageRenderer(bounds: window.bounds)
        let image = renderer.image { _ in
            XCTAssertTrue(window.drawHierarchy(in: window.bounds, afterScreenUpdates: true))
        }
        let item = XCTAttachment(image: image)
        item.name = name
        item.lifetime = .keepAlways
        add(item)
    }

    private func withStore(_ run: (SKTestSession, Store, Catalog.Offer) async throws -> Void) async throws {
        #if !targetEnvironment(simulator)
        throw Store.Issue.notLocal
        #else
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "Products", withExtension: "storekit"))
        let catalog = try JSONDecoder().decode(Catalog.self, from: Data(contentsOf: url))
        let offer = try XCTUnwrap(catalog.products.first)
        let session = try SKTestSession(contentsOf: url)
        session.resetToDefaultState()
        session.clearTransactions()
        session.disableDialogs = true
        defer {
            session.clearTransactions()
            session.resetToDefaultState()
        }
        XCTAssertTrue(session.allTransactions().isEmpty)
        let store = Store.shared
        let updates = store.listen()
        defer { updates.cancel() }
        try await store.load(identifier: offer.productID)
        try await run(session, store, offer)
        #endif
    }

    func testCatalog() async throws {
        try await withStore { _, store, offer in
            let product = try XCTUnwrap(store.product)
            XCTAssertEqual(product.id, offer.productID)
            XCTAssertFalse(product.displayName.isEmpty)
            XCTAssertEqual(product.price, Decimal(string: offer.displayPrice, locale: Locale(identifier: "en_US_POSIX")))
            try await store.restore()
            XCTAssertFalse(store.unlocked)
        }
    }

    func testPurchaseAndRestore() async throws {
        try await withStore { session, store, offer in
            let purchase = try await store.purchase()
            let ticket = try XCTUnwrap(purchase)
            XCTAssertEqual(ticket.environment, .xcode)
            XCTAssertTrue(store.unlocked)
            XCTAssertEqual(session.allTransactions().count, 1)
            XCTAssertEqual(session.allTransactions().first?.productIdentifier, offer.productID)
            try capture("purchase")
            let fresh = Store()
            try await fresh.load(identifier: offer.productID)
            XCTAssertFalse(fresh.unlocked)
            try await fresh.restore()
            XCTAssertTrue(fresh.unlocked)
            XCTAssertEqual(session.allTransactions().count, 1)
        }
    }

    func testRefundRevokesAccess() async throws {
        try await withStore { session, store, _ in
            _ = try await store.purchase()
            XCTAssertTrue(store.unlocked)
            let sale = try XCTUnwrap(session.allTransactions().first)
            try session.refundTransaction(identifier: sale.identifier)
            let deadline = ContinuousClock.now.advanced(by: .seconds(8))
            repeat {
                if try await store.checkRefund() { break }
                try await Task.sleep(for: .milliseconds(100))
            } while ContinuousClock.now < deadline
            XCTAssertFalse(store.unlocked)
            XCTAssertEqual(store.status, "Purchase refunded")
            try capture("refund")
        }
    }

    func testPurchaseFailure() async throws {
        try await withStore { session, store, _ in
            try await session.setSimulatedError(.purchase(.purchaseNotAllowed), forAPI: .purchase)
            do {
                _ = try await store.purchase()
                XCTFail("StoreKit did not reject the purchase")
            } catch Product.PurchaseError.purchaseNotAllowed {}
            XCTAssertEqual(store.status, "Purchase failed")
            XCTAssertFalse(store.unlocked)
            try capture("failure")
            try await store.restore()
            XCTAssertFalse(store.unlocked)
            try await session.setSimulatedError(nil, forAPI: .purchase)
        }
    }

    func testAskToBuyApproval() async throws {
        try await withStore { session, store, _ in
            session.askToBuyEnabled = true
            let pending = try await store.purchase()
            XCTAssertNil(pending)
            XCTAssertFalse(store.unlocked)
            XCTAssertEqual(store.status, "Awaiting approval")
            let sale = try XCTUnwrap(session.allTransactions().first)
            XCTAssertTrue(sale.pendingAskToBuyConfirmation)
            try capture("pending")
            try session.approveAskToBuyTransaction(identifier: sale.identifier)
            let deadline = ContinuousClock.now.advanced(by: .seconds(8))
            while !store.unlocked && ContinuousClock.now < deadline {
                try await Task.sleep(for: .milliseconds(100))
            }
            XCTAssertTrue(store.unlocked)
            XCTAssertEqual(store.status, "Purchase approved")
            try await store.restore()
            XCTAssertTrue(store.unlocked)
        }
    }

    func testAskToBuyDeclined() async throws {
        try await withStore { session, store, _ in
            session.askToBuyEnabled = true
            let pending = try await store.purchase()
            XCTAssertNil(pending)
            let sale = try XCTUnwrap(session.allTransactions().first)
            XCTAssertTrue(sale.pendingAskToBuyConfirmation)
            try session.declineAskToBuyTransaction(identifier: sale.identifier)
            XCTAssertFalse(session.allTransactions().contains { $0.pendingAskToBuyConfirmation })
            try await store.restore()
            XCTAssertFalse(store.unlocked)
        }
    }
}
