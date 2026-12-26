import XCTest

final class LaunchTests: XCTestCase {
    @MainActor
    func testSharedPageLaunches() {
        let app = XCUIApplication()
        app.launch()
        XCTAssertTrue(app.webViews.firstMatch.waitForExistence(timeout: 15))
    }
}
