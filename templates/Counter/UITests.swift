import XCTest

final class CounterTests: XCTestCase {
    @MainActor
    func testPersistence() {
        let app = XCUIApplication()
        app.launch()
        let reset = app.buttons["count.reset"]
        XCTAssertTrue(reset.waitForExistence(timeout: 10))
        reset.tap()
        app.buttons["count.add"].tap()
        XCTAssertEqual(app.staticTexts["count.value"].label, "1")
        app.terminate()
        app.launch()
        XCTAssertTrue(reset.waitForExistence(timeout: 10))
        XCTAssertEqual(app.staticTexts["count.value"].label, "1")
        reset.tap()
    }
}
